"""Authenticated A2A discovery shared by Desktop and task dispatch."""

import json
import re
import socket
from urllib.parse import urlsplit

import httpx


class DiscoveryError(Exception):
    pass


def endpoint(origin, card):
    if card.get("capabilities", {}).get("pushNotifications") is not True:
        raise DiscoveryError("The agent does not support push notifications.")
    for item in card["supportedInterfaces"]:
        if item["protocolBinding"] != "JSONRPC" or item["protocolVersion"] != "1.0":
            continue
        url = item["url"]
        if (
            url.startswith(origin + "/")
            and not re.search(r"[\s\\?#\x00-\x1f]", url)
            and urlsplit(url).netloc == urlsplit(origin).netloc
        ):
            return url, item.get("tenant")
    raise DiscoveryError(
        "The card needs an A2A 1.0 JSON-RPC endpoint on the same host and port."
    )


def agent_origin(value):
    """Pin a short tunnel name to the numeric origin advertised by the peer."""
    url = urlsplit(value)
    if url.scheme == "https" or url.hostname in ("localhost", "127.0.0.1", "::1"):
        return value
    try:
        results = socket.getaddrinfo(url.hostname, url.port, type=socket.SOCK_STREAM)
    except OSError:
        raise DiscoveryError(
            "Cannot resolve the agent tunnel name on the gateway."
        ) from None
    if {addr[0] for *_, addr in results} != {"127.0.0.1"}:
        raise DiscoveryError(
            "The HTTP agent name must resolve only to 127.0.0.1 on the gateway."
        )
    return f"http://127.0.0.1:{url.port}"


def read_json(response):
    response.raise_for_status()
    raw = bytearray()
    for chunk in response.iter_raw():
        raw.extend(chunk)
        if len(raw) > 65536:
            raise ValueError("Oversized peer response.")
    return json.loads(raw.decode("utf-8"))


def client(bearer):
    # Credentials never enter a model-visible tool call, URL, proxy or redirect.
    headers = {
        "Authorization": "Bearer " + bearer,
        "A2A-Version": "1.0",
        "Accept-Encoding": "identity",
    }
    return httpx.Client(
        headers=headers, timeout=10, follow_redirects=False, trust_env=False
    )


def discover(client, origin):
    """Fetch the card only. Never echo a remote message, URL or credential."""
    try:
        with client.stream("GET", origin + "/.well-known/agent-card.json") as response:
            return endpoint(origin, read_json(response))
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403):
            raise DiscoveryError("Access denied. Check the shared secret.") from None
        raise DiscoveryError(
            f"Agent Card request returned HTTP {status}. Check the agent URL."
        ) from None
    except httpx.TimeoutException:
        raise DiscoveryError(
            "The agent timed out. Check the address and port."
        ) from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise DiscoveryError(
            "Could not connect. Check the address, port and agent service."
        ) from None
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        raise DiscoveryError("The response was not a valid A2A Agent Card.") from None
