"""Default-profile Desktop editor. Shared secrets are write-only."""

import hashlib
import re
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from hermes_cli import config as hermes
from hermes_cli.config import ConfigStore, ConfigWriteError
from hermes_constants import get_default_hermes_root, get_hermes_home

# Hermes mounts plugin_api.py as a standalone module, outside the agent package.
_spec = spec_from_file_location(
    __name__ + "_discovery", Path(__file__).with_name("discovery.py")
)
discovery = module_from_spec(_spec)
_spec.loader.exec_module(discovery)

router = APIRouter()
# A save touches both .env and config.yaml. Keep editor requests together.
settings_lock = Lock()
PLUGIN = "hermes-a2a-async"
SETTINGS = f"plugins.entries.{PLUGIN}.settings"
FIELDS = {"agent", "url", "token"}


def require(ok, message):
    if not ok:
        raise HTTPException(409, message)


def section(config, path):
    for key in path.split("."):
        config = config.get(key, {})
        require(isinstance(config, dict), f"Invalid {path} settings.")
    return config


def check_origin(value, *, agent=False):
    message = (
        "Use HTTPS or a local HTTP tunnel for the agent URL."
        if agent
        else "Enter an HTTP or HTTPS callback base URL without a path or trailing slash."
    )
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
                not agent
                or url.scheme == "https"
                or url.hostname in ("localhost", "127.0.0.1", "::1")
                or (
                    url.port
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


def default_profile():
    require(
        get_hermes_home().resolve() == get_default_hermes_root().resolve(),
        "Open A2A Async on the default profile.",
    )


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
            key not in variables, "Choose distinct agent names for separate secrets."
        )
        variables.add(key)
        check_origin(row["url"], agent=True)


def snapshot():
    default_profile()
    store = ConfigStore.active()
    version = store.cas_version()
    config = store.read("raw", on_error="raise")
    settings = section(config, SETTINGS)
    base, agents = settings.get("callback_base_url", ""), settings.get("agents", [])
    validate(base, agents)
    local = hermes.load_env()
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
                "has_secret": bool(local.get(key)),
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


def check_token(token):
    require(
        16 <= len(token) <= 512 and re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", token),
        "Use 16–512 letters, digits or . _ ~ + / - with optional trailing = padding.",
    )


@router.post("/agents/test")
def test_connection(body: dict):
    default_profile()
    name, url, token = body.get("agent"), body.get("url"), body.get("token", "")
    key = variable(name)
    check_origin(url, agent=True)
    require(isinstance(token, str), "Enter a shared secret.")
    if not token:
        # A saved credential must never be sent to a different destination.
        with settings_lock:
            agents = snapshot()[3]["agents"]
            require(
                any(row["agent"] == name and row["url"] == url for row in agents),
                "Enter the shared secret to test a new address.",
            )
            token = hermes.load_env().get(key)
            require(token, "Enter a shared secret.")
    check_token(token)
    try:
        origin = discovery.agent_origin(url)
        with discovery.client(token) as client:
            discovery.discover(client, origin)
    except discovery.DiscoveryError as exc:
        return {"ok": False, "message": str(exc)}
    return {
        "ok": True,
        "message": "Connected. A2A push supported. Callback not tested.",
    }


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
    saved = {row["agent"] for row in previous["agents"] if row["has_secret"]}
    writes = {}
    for row in rows:
        key = variable(row["agent"])
        token = row["token"]
        if token:
            check_token(token)
            writes[key] = token
        else:
            require(
                row["agent"] in saved,
                "Enter a shared secret for each unconfigured agent.",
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
            "Hermes could not save the settings. Check the shared secret and profile permissions.",
        ) from None
