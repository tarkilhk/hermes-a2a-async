# ruff: noqa: N999 -- Hermes loads the repository slug as a plugin package.
"""Async reports for one operator-configured A2A peer."""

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


def settings(services):
    def name(key):
        value = services.settings.get(key)
        if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", value):
            return value
        return None

    return name("agent"), name("route")


@plugin.tool
def delegate_async(
    ctx: ToolCall, agent: str, task: str = "", follow_up_to: str = "", retry_id: str = ""
) -> dict:
    """Delegate a read-only task to the configured async A2A agent. Report acceptance and wait
    for an automatic result in this chat. Supply follow_up_to for a delivered request.
    For an uncertain send, supply only agent and retry_id to resend the original request."""
    allowed, route = settings(ctx.services)
    if not route or agent != allowed:
        return {"error": "Use the configured async agent and signed result route."}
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
    agent, route = settings(ctx.services)
    if (
        not route
        or source.get("platform") != "webhook"
        or source.get("user_id") != f"webhook:{route}"
    ):
        return None
    try:
        runtime = _active[ctx.services.profile_home]
        if key := runtime.ledger.receive(agent, route, event.text):
            runtime.wake(key)
    except Exception as exc:  # noqa: BLE001 -- never pass a failed callback to a new chat.
        log.warning("Could not accept async report (%s)", type(exc).__name__)
    return Skip()
