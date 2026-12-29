"""Default-profile Desktop editor. All credentials are resolved at dispatch."""

import hashlib
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from hermes_cli.config import ConfigStore, ConfigWriteError
from hermes_constants import get_default_hermes_root, get_hermes_home

router = APIRouter()
PLUGIN = "hermes-a2a-async"
SETTINGS = f"plugins.entries.{PLUGIN}.settings"
FIELDS = {"agent", "url", "callback_base_url", "bearer_env"}


def require(ok, message):
    if not ok:
        raise HTTPException(409, message)


def section(config, path):
    for key in path.split("."):
        config = config.get(key, {})
        require(isinstance(config, dict), f"Invalid {path} settings.")
    return config


def check_origin(value, *, agent=False):
    message = "Use an HTTPS or loopback HTTP origin without a path."
    require(
        isinstance(value, str)
        and re.fullmatch(
            r"https?://(?:[A-Za-z0-9._-]+|\[[0-9a-fA-F:]+\])(?::\d+)?", value
        ),
        message,
    )
    try:
        url = urlsplit(value)
        require(
            url.port != 0
            and (
                url.scheme == "https"
                or url.hostname in ("localhost", "127.0.0.1", "::1")
                or (
                    agent
                    and url.port
                    and re.fullmatch(
                        r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?", url.hostname
                    )
                )
            ),
            message,
        )
    except ValueError:
        raise HTTPException(409, message) from None


def validate(base, rows):
    require(isinstance(rows, list) and isinstance(base, str), "Invalid agent settings.")
    if rows or base:
        check_origin(base)
    names, variables = set(), set()
    for row in rows:
        require(
            isinstance(row, dict)
            and row.keys() == FIELDS
            and all(isinstance(v, str) for v in row.values()),
            "Incomplete agent settings.",
        )
        name, variable = row["agent"], row["bearer_env"]
        require(
            re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", name)
            and name not in names,
            "Invalid or duplicate agent name.",
        )
        require(
            re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", variable)
            and variable not in variables,
            "Use a separate bearer variable name for each agent.",
        )
        names.add(name)
        variables.add(variable)
        check_origin(row["url"], agent=True)
        if row["callback_base_url"]:
            check_origin(row["callback_base_url"])


def snapshot():
    require(
        get_hermes_home().resolve() == get_default_hermes_root().resolve(),
        "Open A2A Async on the default profile.",
    )
    store = ConfigStore.active()
    version = store.cas_version()
    config = store.read("raw", on_error="raise")
    settings = section(config, SETTINGS)
    base, agents = settings.get("callback_base_url", ""), settings.get("agents", [])
    require(isinstance(agents, list), "Invalid agent list.")
    # Hermes expands this reference in SDK settings. The Desktop endpoint
    # reads the raw layer and can return only the variable name.
    for row in agents:
        require(
            isinstance(row, dict) and isinstance(row.get("token"), str),
            "Invalid agent credential.",
        )
        match = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", row.pop("token"))
        require(match, "Use an environment reference for the bearer credential.")
        row["bearer_env"] = match[1]
    validate(base, agents)
    revision = hashlib.sha256(repr(version).encode()).hexdigest()
    return (
        store,
        version,
        config,
        {"revision": revision, "callback_base_url": base, "agents": agents},
    )


@router.get("/agents")
def get_agents():
    return snapshot()[3]


@router.put("/agents")
def save_agents(body: dict):
    store, version, config, previous = snapshot()
    require(
        body.get("revision") == previous["revision"],
        "Settings changed. Reload before saving.",
    )
    base, rows = body.get("callback_base_url"), body.get("agents")
    validate(base, rows)
    for row in rows:
        row["token"] = "${" + row.pop("bearer_env") + "}"
    changes = {SETTINGS + ".callback_base_url": base, SETTINGS + ".agents": rows}
    if rows:
        cli = section(config, "platform_toolsets").get("cli", ["hermes-cli"])
        require(isinstance(cli, list), "Invalid local toolset list.")
        if PLUGIN not in cli:
            changes["platform_toolsets.cli"] = [*cli, PLUGIN]
    try:
        store.patch_keys(set_keys=changes, expected_version=version)
    except ConfigWriteError as exc:
        if exc.code == "config_version_conflict":
            raise HTTPException(
                409, "Settings changed. Reload before saving."
            ) from None
        raise HTTPException(
            409, "Hermes could not write the profile. Check managed settings."
        ) from None
    return get_agents()
