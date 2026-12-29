"""Narrow A2A v1.0 JSON-RPC client and private push notification receiver."""

import asyncio
import json
import logging
import re
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from aiohttp import web

from .ledger import Refusal

PATH = "/a2a/notifications"
PORT = 8644
log = logging.getLogger(__name__)


class DiscoveryError(Exception):
    pass


def endpoint(origin, card):
    if card.get("capabilities", {}).get("pushNotifications") is not True:
        raise ValueError("Peer does not advertise push notifications.")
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
    raise ValueError("No same-origin A2A 1.0 JSON-RPC endpoint.")


def request(key, message, callback, token, tenant=None):
    config = {
        "url": callback,
        "authentication": {"scheme": "Bearer", "credentials": token},
    }
    params = {
        "message": {
            "messageId": key,
            "contextId": key,
            "role": "ROLE_USER",
            "parts": [{"mediaType": "text/plain", "text": message}],
        },
        "configuration": {
            "returnImmediately": True,
            "taskPushNotificationConfig": config,
        },
    }
    if tenant:
        params["tenant"] = config["tenant"] = tenant
    return {
        "jsonrpc": "2.0",
        "id": uuid4().hex,
        "method": "SendMessage",
        "params": params,
    }


def read_json(response):
    response.raise_for_status()
    raw = bytearray()
    for chunk in response.iter_raw():
        raw.extend(chunk)
        if len(raw) > 65536:
            raise ValueError("Oversized peer response.")
    return json.loads(raw.decode("utf-8"))


def send(origin, bearer, key, message, callback, token):
    # Credentials never enter a model-visible tool call, URL, proxy or redirect.
    headers = {
        "Authorization": "Bearer " + bearer,
        "A2A-Version": "1.0",
        "Accept-Encoding": "identity",
    }
    with httpx.Client(
        headers=headers, timeout=10, follow_redirects=False, trust_env=False
    ) as client:
        try:
            with client.stream(
                "GET", origin + "/.well-known/agent-card.json"
            ) as response:
                url, tenant = endpoint(origin, read_json(response))
        except (
            httpx.HTTPError,
            KeyError,
            TypeError,
            ValueError,
            AttributeError,
        ) as exc:
            raise DiscoveryError() from exc
        body = request(key, message, callback, token, tenant)
        with client.stream("POST", url, json=body) as response:
            if response.status_code in (400, 401, 403, 404, 405, 413, 415, 422):
                return "rejected", None
            reply = read_json(response)
        if reply["jsonrpc"] != "2.0" or reply["id"] != body["id"]:
            raise ValueError("Unmatched acknowledgement.")
        if "error" in reply:
            if reply["error"]["code"] in (-32600, -32601, -32602):
                return "rejected", None
            raise ValueError("Unconfirmed send.")
        task = reply["result"]["task"]
        if (
            task["contextId"] != key
            or not isinstance(task["id"], str)
            or not task["id"].strip()
            or task["status"]["state"]
            not in ("TASK_STATE_WORKING", "TASK_STATE_SUBMITTED")
        ):
            raise ValueError("Invalid task acknowledgement.")
        return "accepted", task["id"]


def receiver(runtime):
    async def receive(request):
        auth = request.headers.getall("Authorization", [])
        match = (
            re.fullmatch(r"(?i:Bearer) ([A-Za-z0-9_-]{43})", auth[0])
            if len(auth) == 1
            else None
        )
        if not match:
            return web.Response(status=401)
        if (
            request.content_type != "application/a2a+json"
            or "Content-Encoding" in request.headers
        ):
            return web.Response(status=415)
        try:
            body = await asyncio.wait_for(request.read(), timeout=10)
            key = await asyncio.to_thread(runtime.ledger.receive, match[1], body)
        except Refusal as exc:
            return web.Response(status=exc.status)
        except TimeoutError:
            return web.Response(status=408)
        if key:
            runtime.wake(key)
            return web.json_response({"status": "accepted"}, status=202)
        return web.json_response({"status": "duplicate"})

    app = web.Application(client_max_size=16385)
    app.router.add_post(PATH, receive)
    return app


async def listen(runtime):
    # Hermes may not have assigned its process role during plugin setup.
    while runtime.ctx.services.process_role != "gateway":
        await asyncio.sleep(1)
    runtime.wake()
    runner = web.AppRunner(receiver(runtime), access_log=None, auto_decompress=False)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", PORT).start()
        runtime.ready = True
        while True:
            await asyncio.sleep(60)
            await asyncio.to_thread(runtime.ledger.expire)
    except OSError:
        log.error("A2A callback listener unavailable on 127.0.0.1:%d", PORT)
    finally:
        runtime.ready = False
        await runner.cleanup()
