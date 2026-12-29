"""Default-profile settings for Desktop. Only return references, never resolved secrets."""

import hashlib
import json
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from agent.secret_scope import get_secret
from hermes_cli.config import ConfigStore, ConfigWriteError
from hermes_constants import get_default_hermes_root, get_hermes_home

router = APIRouter()
PLUGIN = "hermes-a2a-async"
PAIRS = f"plugins.entries.{PLUGIN}.settings.peers"
ROUTES = "platforms.webhook.extra.routes"
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
FIELDS = {"agent", "url", "callback_url", "bearer_env", "signing_env"}


def require(ok, message):
    if not ok:
        raise HTTPException(409, message)


def section(config, path):
    for key in path.split("."):
        config = config.get(key, {})
        require(isinstance(config, dict), f"Invalid {path} settings.")
    return config


def checked_url(value):
    message = "Use HTTPS or loopback HTTP without credentials, query or fragment."
    try:
        url = urlsplit(value)
        require(url.port != 0, message)
    except ValueError:
        raise HTTPException(409, message) from None
    require(
        value.isascii()
        and not re.search(r"[\s\\?#$%\x00-\x1f\x7f]", value)
        and re.fullmatch(r"(?:[A-Za-z0-9._-]+|\[[0-9a-fA-F:]+\])(?::\d+)?", url.netloc)
        and (
            url.scheme == "https"
            or (
                url.scheme == "http"
                and url.hostname in ("localhost", "127.0.0.1", "::1")
            )
        ),
        message,
    )
    return url


def route_for(row):
    require(
        isinstance(row, dict)
        and row.keys() == FIELDS
        and all(isinstance(v, str) for v in row.values()),
        "Incomplete agent settings.",
    )
    require(NAME.fullmatch(row["agent"]), "Invalid agent name.")
    for field in ("bearer_env", "signing_env"):
        require(ENV.fullmatch(row[field]), "Enter environment variable names only.")
    origin = checked_url(row["url"])
    require(not origin.path, "Use the agent origin without a path or trailing slash.")
    callback = row["callback_url"]
    path = callback if callback.startswith("/webhooks/") else checked_url(callback).path
    route = path.removeprefix("/webhooks/")
    require(
        path == "/webhooks/" + route and NAME.fullmatch(route),
        "Callback URL must end in /webhooks/<route>.",
    )
    return route


def definitions(row):
    # Hermes uses the origin and auth for dispatch. The callback URL records the
    # peer's view of the receiver (possibly via a tunnel), never a bind address.
    return (
        {
            "url": row["url"],
            "timeout": 10,
            "callback_url": row["callback_url"],
            "auth": {"type": "bearer", "token": "${" + row["bearer_env"] + "}"},
        },
        {
            "signature": "generic",
            "secret": "${" + row["signing_env"] + "}",
            "prompt": "{__raw__}",
            "toolsets": [],
            "deliver": "log",
        },
    )


def env_name(value):
    match = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", str(value))
    require(
        match,
        "A mapped agent uses credentials outside this editor. No values were loaded.",
    )
    return match[1]


def snapshot():
    require(
        get_hermes_home().resolve() == get_default_hermes_root().resolve(),
        "Open A2A Async on the default profile.",
    )
    store = ConfigStore.active()
    version = store.cas_version()
    config = store.read("raw", on_error="raise")
    pairs = section(config, PAIRS.rsplit(".", 1)[0]).get("peers", [])
    require(isinstance(pairs, list), "Invalid async agent list.")
    peers, routes = section(config, "a2a_agents"), section(config, ROUTES)
    rows = []
    for pair in pairs:
        require(
            isinstance(pair, dict)
            and pair.keys() == {"agent", "route"}
            and all(isinstance(v, str) and NAME.fullmatch(v) for v in pair.values()),
            "Invalid async agent mapping.",
        )
        agent, route = pair["agent"], pair["route"]
        if agent not in peers and route not in routes:
            rows.append(
                {
                    **pair,
                    "url": "",
                    "callback_url": "",
                    "bearer_env": "",
                    "signing_env": "",
                }
            )
            continue
        peer, hook = peers.get(agent), routes.get(route)
        conflict = f"{agent} has external native settings. Resolve the conflict before editing."
        require(
            isinstance(peer, dict)
            and isinstance(hook, dict)
            and isinstance(peer.get("auth"), dict)
            and "callback_url" in peer,
            conflict,
        )
        row = {
            "agent": agent,
            "url": peer.get("url"),
            "callback_url": peer["callback_url"],
            "bearer_env": env_name(peer["auth"].get("token")),
            "signing_env": env_name(hook.get("secret")),
        }
        require(route_for(row) == route and definitions(row) == (peer, hook), conflict)
        rows.append({**row, "route": route})
    revision = hashlib.sha256(repr(version).encode()).hexdigest()
    return store, version, config, {"revision": revision, "agents": rows}


@router.get("/agents")
def get_agents():
    return snapshot()[3]


def entry_key(prefix, name):
    return prefix + "." + name.replace(".", r"\.")


@router.put("/agents")
def save_agents(body: dict):
    store, version, config, previous = snapshot()
    require(
        body.get("revision") == previous["revision"],
        "Settings changed. Reload before saving.",
    )
    rows = body.get("agents")
    require(isinstance(rows, list), "Expected a list of agents.")
    peers, routes = section(config, "a2a_agents"), section(config, ROUTES)
    owned = set()
    for row in previous["agents"]:
        if row["url"]:
            owned.update(
                (entry_key("a2a_agents", row["agent"]), entry_key(ROUTES, row["route"]))
            )

    subscriptions = store.home / "webhook_subscriptions.json"
    dynamic = (
        json.loads(subscriptions.read_text(encoding="utf-8-sig"))
        if subscriptions.exists()
        else {}
    )
    pairs, changes, variables = [], {}, set()
    for row in rows:
        route = route_for(row)
        agent = row["agent"]
        for field in ("bearer_env", "signing_env"):
            require(
                row[field] not in variables,
                "Each credential needs a separate variable.",
            )
            variables.add(row[field])
        peer_key = entry_key("a2a_agents", agent)
        route_key = entry_key(ROUTES, route)
        require(
            peer_key not in changes and (agent not in peers or peer_key in owned),
            f"Agent {agent} is already in use.",
        )
        require(
            route_key not in changes
            and route not in dynamic
            and (route not in routes or route_key in owned),
            f"Webhook {route} is already in use.",
        )
        changes[peer_key], changes[route_key] = definitions(row)
        pairs.append({"agent": agent, "route": route})

    # Hermes leaves unresolved references as literal strings. Never enable a
    # route whose HMAC key would be a predictable placeholder.
    for name in sorted(variables):
        secret = get_secret(name)
        require(
            secret
            and secret.strip()
            and secret != "INSECURE_NO_AUTH"
            and "${" not in secret,
            f"Check {name} in the gateway environment. Restart the gateway after provisioning it, then retry.",
        )
    if pairs:
        webhook = section(config, "platforms.webhook")
        extra = section(webhook, "extra")
        require(
            webhook.get("enabled") is True
            or extra.get("host", "127.0.0.1") == "127.0.0.1",
            "Configure the existing non-loopback webhook receiver in Hermes first.",
        )
        changes["platforms.webhook.enabled"] = True
        for field, default in (("host", "127.0.0.1"), ("port", 8644)):
            if field not in extra:
                changes["platforms.webhook.extra." + field] = default
        cli = section(config, "platform_toolsets").get("cli", ["hermes-cli"])
        require(isinstance(cli, list), "Invalid local toolset list.")
        changes["platform_toolsets.cli"] = cli + [
            t for t in ("a2a", PLUGIN) if t not in cli
        ]
    changes[PAIRS] = pairs
    try:
        store.patch_keys(
            set_keys=changes,
            unset_keys=owned - changes.keys(),
            expected_version=version,
        )
    except ConfigWriteError as exc:
        if exc.code == "config_version_conflict":
            raise HTTPException(
                409, "Settings changed. Reload before saving."
            ) from None
        raise HTTPException(
            409, "Hermes could not write the profile. Check managed settings."
        ) from None
    return get_agents()
