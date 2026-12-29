import logging
import re
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

from hermes_sdk import Plugin, SetupContext, ToolCall

from . import transport
from .delivery import recover
from .ledger import Ledger

plugin = Plugin()
plugin.skill("async", "guide/SKILL.md")
log = logging.getLogger(__name__)
_active = {}


@dataclass
class Runtime:
    ctx: SetupContext
    ledger: Ledger
    ready: bool = False

    def secrets(self):
        return {
            name: secret
            for name, (_, secret, _) in configured(self.ctx.services.settings).items()
            if secret.strip() and "${" not in secret
        }

    def wake(self, key=None):
        if rows := self.ledger.pending(key):
            self.ctx.spawn(recover(self.ctx.services, self.ledger, rows))


@plugin.setup
def setup(ctx: SetupContext):
    if ctx.services.profile != "default":
        return
    home = ctx.services.profile_home
    runtime = _active[home] = Runtime(ctx, Ledger(ctx.services.data_dir))

    def cleanup():
        if _active.get(home) is runtime:
            del _active[home]

    ctx.on_cleanup(cleanup)
    if ctx.services.settings.get("callback_base_url"):
        ctx.spawn(transport.listen(runtime))
    else:
        runtime.wake()


def origin(value, *, agent=False):
    try:
        url = urlsplit(value)
        if (
            isinstance(value, str)
            and value.isascii()
            and url.port != 0
            and re.fullmatch(
                r"https?://(?:[A-Za-z0-9._-]+|\[[0-9a-fA-F:]+\])(?::\d+)?", value
            )
            and (
                not agent
                or url.scheme == "https"
                or url.hostname in ("localhost", "127.0.0.1", "::1")
                or (
                    url.port
                    and re.fullmatch(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?", url.hostname)
                )
            )
        ):
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise ValueError(
        "Use HTTPS or a local HTTP tunnel for the agent URL."
        if agent
        else "Enter an HTTP or HTTPS callback base URL without a path or trailing slash."
    )


def agent_origin(value):
    """Pin a short tunnel name to the numeric origin advertised by the peer."""
    url = urlsplit(value)
    if url.scheme == "https" or url.hostname in ("localhost", "127.0.0.1", "::1"):
        return value
    try:
        results = socket.getaddrinfo(url.hostname, url.port, type=socket.SOCK_STREAM)
    except OSError:
        raise ValueError(
            "Cannot resolve the agent tunnel name on the gateway."
        ) from None
    if {addr[0] for *_, addr in results} != {"127.0.0.1"}:
        raise ValueError(
            "The HTTP agent name must resolve only to 127.0.0.1 on the gateway."
        )
    return f"http://127.0.0.1:{url.port}"


def configured(settings):
    agents = settings.get("agents", [])
    if not isinstance(agents, list):
        raise ValueError("Invalid async agent list.")
    peers = {}
    for row in agents:
        if (
            not isinstance(row, dict)
            or set(row) != {"agent", "url", "token"}
            or not all(isinstance(v, str) for v in row.values())
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", row["agent"])
            or row["agent"] in peers
        ):
            raise ValueError("Invalid or duplicate async agent.")
        base = origin(settings.get("callback_base_url"))
        peers[row["agent"]] = (
            origin(row["url"], agent=True),
            row["token"],
            base + transport.PATH,
        )
    return peers


@plugin.tool
def delegate_async(
    ctx: ToolCall,
    agent: str = "",
    task: str = "",
    follow_up_to: str = "",
    retry_id: str = "",
) -> dict:
    """Call without arguments to list async agents. Provide agent and task to delegate
    work under the remote agent’s normal permissions. Report acceptance and wait for an automatic result in this chat.
    Use the same agent for a follow_up_to on a delivered request or a retry_id on
    an uncertain send. Omit task when retrying."""
    runtime = _active.get(ctx.services.profile_home)
    if (
        not runtime
        or ctx.session.platform != "local"
        or ctx.session.cron
        or ctx.session.fork_origin
        or not ctx.session_id
        or ctx.services.process_role != "gateway"
    ):
        return {
            "error": "Requires a gateway-owned local conversation in the default profile."
        }
    try:
        peers = configured(ctx.services.settings)
        if not any((agent, task, follow_up_to, retry_id)):
            return {"agents": list(peers), "receiver_ready": runtime.ready}
        if not isinstance(agent, str) or agent not in peers:
            return {"error": "Choose a configured async agent.", "agents": list(peers)}
        if not runtime.ready:
            return {
                "error": "Callback receiver unavailable. Check the gateway and restart after configuration."
            }
        url, bearer, callback = peers[agent]
        if not bearer or not bearer.strip() or "${" in bearer:
            return {"error": "Agent authentication is not configured."}
        if task and (bearer in task or ctx.services.redaction.redact(task) != task):
            return {"error": "Remove sensitive data before delegating."}
        url = agent_origin(url)
        key, message = runtime.ledger.prepare(
            agent, url, callback, ctx.session_id, task, follow_up_to, retry_id
        )
    except ValueError as exc:
        return {"error": str(exc)}
    try:
        status, task_id = transport.send(url, bearer, key, message, callback)
    except transport.DiscoveryError:
        if not retry_id:
            runtime.ledger.sent(key, "rejected")
            return {
                "error": "No task sent. Check agent access and A2A 1.0 push support."
            }
        status, task_id = "uncertain", None
    except Exception as exc:  # An acknowledgement can be lost after durable acceptance.
        log.warning("Unconfirmed A2A send %s (%s)", key, type(exc).__name__)
        status, task_id = "uncertain", None
    # The first send may already have been accepted.
    if retry_id and status == "rejected":
        status = "uncertain"
    return {"request_id": key, "status": runtime.ledger.sent(key, status, task_id)}
