"""Default-profile Desktop editor. Bearer tokens are write-only."""

import hashlib
import re
from threading import Lock
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from hermes_cli import config as hermes
from hermes_cli.config import ConfigStore, ConfigWriteError
from hermes_constants import get_default_hermes_root, get_hermes_home

router = APIRouter()
# A save touches both .env and config.yaml. Keep editor requests together.
settings_lock = Lock()
PLUGIN = "hermes-a2a-async"
SETTINGS = f"plugins.entries.{PLUGIN}.settings"
FIELDS = {"agent", "url", "callback_base_url", "token"}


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
                    and re.fullmatch(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?", url.hostname)
                )
            ),
            message,
        )
    except ValueError:
        raise HTTPException(409, message) from None


def variable(name):
    require(
        isinstance(name, str)
        and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", name),
        "Invalid agent name.",
    )
    slug = re.sub("[.-]", "_", name.upper())
    return ("_" if slug[0].isdigit() else "") + slug + "_A2A_BEARER"


def token_status(key):
    # A token supplied by the gateway must never be shadowed by a UI write.
    local = hermes.load_env().get(key)
    value = hermes.get_env_value(key)
    if value and value != local:
        return "managed"
    if local:
        return "saved"
    return "missing"


def default_profile():
    require(
        get_hermes_home().resolve() == get_default_hermes_root().resolve(),
        "Open A2A Async on the default profile.",
    )


@router.post("/token-status")
def check_token(body: dict):
    default_profile()
    with settings_lock:
        return {"status": token_status(variable(body.get("agent")))}


def validate(base, rows):
    require(isinstance(rows, list) and isinstance(base, str), "Invalid agent settings.")
    if rows or base:
        check_origin(base)
    variables = set()
    for row in rows:
        require(
            isinstance(row, dict)
            and row.keys() == FIELDS
            and all(isinstance(v, str) for v in row.values()),
            "Incomplete agent settings.",
        )
        key = variable(row["agent"])
        require(
            key not in variables, "Choose distinct agent names for separate tokens."
        )
        variables.add(key)
        check_origin(row["url"], agent=True)
        if row["callback_base_url"]:
            check_origin(row["callback_base_url"])


def snapshot():
    default_profile()
    store = ConfigStore.active()
    version = store.cas_version()
    config = store.read("raw", on_error="raise")
    settings = section(config, SETTINGS)
    base, agents = settings.get("callback_base_url", ""), settings.get("agents", [])
    validate(base, agents)
    public = []
    for row in agents:
        key = variable(row["agent"])
        require(
            row["token"] == "${" + key + "}",
            "The saved token reference does not match the agent name.",
        )
        public.append(
            {
                "agent": row["agent"],
                "url": row["url"],
                "callback_base_url": row["callback_base_url"],
                "token_status": token_status(key),
            }
        )
    revision = hashlib.sha256(repr(version).encode()).hexdigest()
    return (
        store,
        version,
        config,
        {"revision": revision, "callback_base_url": base, "agents": public},
    )


@router.get("/agents")
def get_agents():
    with settings_lock:
        return snapshot()[3]


@router.put("/agents")
def save_agents(body: dict):
    with settings_lock:
        return update(body)


def update(body):
    store, version, config, previous = snapshot()
    require(
        body.get("revision") == previous["revision"],
        "Settings changed. Reload before saving.",
    )
    base, rows = body.get("callback_base_url"), body.get("agents")
    validate(base, rows)
    writes = {}
    for row in rows:
        key = variable(row["agent"])
        status = token_status(key)
        token = row["token"]
        if token:
            require(status != "managed", "This token is provided by the gateway.")
            require(
                re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", token),
                "Enter the bearer token alone, without a prefix or spaces.",
            )
            writes[key] = token
        else:
            require(
                status != "missing", "Enter a bearer token for each unconfigured agent."
            )
        row["token"] = "${" + key + "}"
    changes = {SETTINGS + ".callback_base_url": base, SETTINGS + ".agents": rows}
    if rows:
        cli = section(config, "platform_toolsets").get("cli", ["hermes-cli"])
        require(isinstance(cli, list), "Invalid local toolset list.")
        if PLUGIN not in cli:
            changes["platform_toolsets.cli"] = [*cli, PLUGIN]
    persist(store, version, changes, writes)
    return snapshot()[3]


def persist(store, version, changes, writes):
    # Validate the entire batch before writing. Restore only our own changes
    # if another editor wins the config version check or a later write fails.
    originals = {}
    try:
        for key in writes:
            hermes.require_env_writable(key, "set")
            hermes.validate_env_var_name_for_write(key)
        for key, value in writes.items():
            originals[key] = hermes.load_env().get(key)
            hermes.save_env_value(key, value)
            if hermes.load_env().get(key) != value:
                raise ValueError("Credential write failed")
        store.patch_keys(set_keys=changes, expected_version=version)
    except Exception as exc:
        try:
            for key, original in originals.items():
                if hermes.load_env().get(key) != writes[key]:
                    continue
                if original is None:
                    hermes.remove_env_value(key, only_if_stored=True)
                else:
                    hermes.save_env_value(key, original)
        except Exception:
            raise HTTPException(
                409, "Save incomplete. Check your Hermes credentials before retrying."
            ) from None
        if isinstance(exc, ConfigWriteError) and exc.code == "config_version_conflict":
            raise HTTPException(
                409, "Settings changed. Reload before saving."
            ) from None
        raise HTTPException(
            409,
            "Hermes could not save the settings. Check the token and profile permissions.",
        ) from None
