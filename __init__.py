# ruff: noqa: N999 -- Hermes loads the repository slug as a plugin package.
"""Async reports for operator-configured A2A peers."""

import logging
import re
from dataclasses import dataclass

from hermes_sdk import HookContext, Plugin, SetupContext, ToolCall, gateway
from hermes_sdk.hooks import Inbound, Skip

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

    def wake(self, request_id=None):
        rows = self.ledger.pending(request_id)
        if rows:
            self.ctx.spawn(recover(self.ctx.services, self.ledger, rows))


@plugin.setup
def setup(ctx: SetupContext):
    if ctx.services.profile != "default":
        return
    home = ctx.services.profile_home
    runtime = Runtime(ctx, Ledger(ctx.services.data_dir))
    _active[home] = runtime

    def cleanup():
        if _active.get(home) is runtime:
            del _active[home]

    ctx.on_cleanup(cleanup)
    runtime.wake()


_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")


def peer_routes(peers):
    """Require one distinct, signed webhook per named native A2A peer."""
    if not isinstance(peers, list):
        raise ValueError("Set Async peers to a list of agent and route pairs.")
    routes = {}
    agents = {}
    for index, peer in enumerate(peers, 1):
        if (
            not isinstance(peer, dict)
            or set(peer) != {"agent", "route"}
            or not all(isinstance(v, str) and _NAME.fullmatch(v) for v in peer.values())
        ):
            raise ValueError(f"Async peer {index} needs exactly an agent name and a route name.")
        agent, route = peer["agent"], peer["route"]
        if agent in routes or route in agents:
            raise ValueError(f"Async peer {index} repeats an agent or webhook route.")
        routes[agent] = route
        agents[route] = agent
    return routes, agents


@plugin.tool
def delegate_async(
    ctx: ToolCall, agent: str = "", task: str = "", follow_up_to: str = "", retry_id: str = ""
) -> dict:
    """Call without arguments to list async agents. Provide agent and task to delegate
    read-only work. Report acceptance and wait for an automatic result in this chat.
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
        return {"error": "Requires a gateway-owned local conversation in the default profile."}
    try:
        routes, _ = peer_routes(ctx.services.settings.get("peers", []))
        if not any((agent, task, follow_up_to, retry_id)):
            return {"agents": list(routes)}
        if not isinstance(agent, str) or agent not in routes:
            return {"error": "Choose a configured async agent.", "agents": list(routes)}
        route = routes[agent]
        key, message = runtime.ledger.prepare(
            agent, route, ctx.session_id, task, follow_up_to, retry_id
        )
    except ValueError as exc:
        return {"error": str(exc)}
    try:
        reply = ctx.services.tools.call(
            "a2a_call", {"agent": agent, "message": message, "context_id": key}
        )
    except Exception:  # noqa: BLE001 -- nested tool failures may follow remote acceptance.
        reply = None
    status = "uncertain"
    if isinstance(reply, str) and reply.startswith(f"[{agent} · context {key} · working]\n"):
        status = "accepted"
    elif (isinstance(reply, dict) and "error" in reply) or (
        isinstance(reply, str)
        and reply.startswith(
            ("Error: unknown agent ", "Peer '", f"Error: peer '{agent}' rejected auth")
        )
    ):
        status = "rejected"
    if status != "uncertain":
        runtime.ledger.sent(key, status)
    return {"request_id": key, "status": status}


@plugin.on(gateway.before_dispatch)
def on_report(ctx: HookContext, event: Inbound):
    source = event.source_view
    if source.get("platform") != "webhook":
        return None
    user = source.get("user_id")
    if not isinstance(user, str) or not user.startswith("webhook:"):
        return None
    route = user.removeprefix("webhook:")
    peers = ctx.services.settings.get("peers", [])
    try:
        _, agents = peer_routes(peers)
    except ValueError as exc:
        # Keep listed callbacks out of ordinary chats even if the list is ambiguous.
        if isinstance(peers, list) and any(
            isinstance(peer, dict) and peer.get("route") == route for peer in peers
        ):
            log.warning("Ignoring async report: %s", exc)
            return Skip()
        return None
    if route not in agents:
        return None
    try:
        runtime = _active[ctx.services.profile_home]
        if key := runtime.ledger.receive(agents[route], route, event.text):
            runtime.wake(key)
    except Exception as exc:  # noqa: BLE001 -- never pass a failed callback to a new chat.
        log.warning("Could not accept async report (%s)", type(exc).__name__)
    return Skip()
