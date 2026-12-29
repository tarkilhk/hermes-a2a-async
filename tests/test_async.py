import asyncio
import hmac
import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

spec = importlib.util.spec_from_file_location(
    "async_plugin", Path(__file__).resolve().parents[1] / "__init__.py"
)
plugin = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = plugin
spec.loader.exec_module(plugin)
delivery = plugin.delivery


class AsyncTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        services = SimpleNamespace(
            profile_home=self.home,
            data_dir=self.home,
            profile="default",
            process_role="gateway",
            settings={
                "callback_base_url": "http://127.0.0.1:9988",
                "agents": [
                    {
                        "agent": "researcher",
                        "url": "https://agent.example.org",
                        "token": "test-agent-token",
                    },
                    {
                        "agent": "reviewer",
                        "url": "https://other.example.org",
                        "token": "test-other-token",
                    },
                ],
            },
            redaction=SimpleNamespace(redact=lambda t: t),
        )
        self.ctx = SimpleNamespace(
            services=services,
            session_id="A",
            session=SimpleNamespace(platform="local", cron=None, fork_origin=""),
        )
        self.spawned = []
        plugin.setup(
            SimpleNamespace(
                services=services, spawn=self.spawned.append, on_cleanup=self.addCleanup
            )
        )
        self.runtime = plugin._active[self.home]
        self.runtime.ready = True
        self.db = self.runtime.ledger
        self.call = self.enterContext(patch.object(plugin.transport, "send"))
        self.call.side_effect = lambda *args: ("accepted", args[2])

    def tearDown(self):
        for coro in self.spawned:
            coro.close()

    def ask(self, task="check", **kw):
        return plugin.delegate_async(self.ctx, "researcher", task, **kw)

    def receive(self, key, **kw):
        secret = next(c.args[1] for c in self.call.call_args_list if c.args[2] == key)
        body = event(key, **kw)
        return self.db.receive(sign(secret, body), body, self.runtime.secrets())

    def test_discovery_and_permissions(self):
        self.assertEqual(
            plugin.delegate_async(self.ctx),
            {"agents": ["researcher", "reviewer"], "receiver_ready": True},
        )
        self.assertIn(
            "error", plugin.delegate_async(self.ctx, "https://example.org", "hello")
        )
        self.assertIn("error", self.ask("test-agent-token"))
        self.runtime.ready = False
        self.assertIn("error", self.ask())
        self.runtime.ready = True
        self.ctx.session.platform = "discord"
        self.assertIn("error", self.ask())
        self.ctx.session.platform = "local"
        self.ctx.services.settings["agents"].pop(0)
        self.assertIn("error", self.ask())
        self.call.assert_not_called()

    def test_invalid_configuration_blocks_dispatch(self):
        for agents in (
            None,
            {},
            [None],
            [{"agent": "a"}],
            self.ctx.services.settings["agents"] * 2,
        ):
            self.ctx.services.settings["agents"] = agents
            self.assertIn("error", self.ask())
        self.call.assert_not_called()

    @patch.object(plugin.discovery.socket, "getaddrinfo")
    def test_short_tunnel_name_pins_dispatch_to_loopback(self, resolve):
        self.ctx.services.settings["callback_base_url"] = "http://gateway.lan:8644"
        self.ctx.services.settings["agents"][0]["url"] = "http://researcher:9000"
        local = (2, 1, 6, "", ("127.0.0.1", 9000))
        remote = (2, 1, 6, "", ("192.0.2.1", 9000))
        resolve.side_effect = [OSError(), [], [remote], [local, remote], [local]]
        for _ in range(4):
            self.assertIn("error", self.ask())
        self.call.assert_not_called()
        self.assertEqual(self.ask()["status"], "accepted")
        self.assertEqual(self.call.call_args.args[0], "http://127.0.0.1:9000")
        self.assertEqual(
            self.call.call_args.args[-1], "http://gateway.lan:8644/a2a/notifications"
        )

    def test_two_peers_return_out_of_order(self):
        first = self.ask()["request_id"]
        self.ctx.session_id = "B"
        second = plugin.delegate_async(self.ctx, "reviewer", "Review")["request_id"]
        calls = self.call.call_args_list
        self.assertEqual(calls[0].args[-1], "http://127.0.0.1:9988/a2a/notifications")
        self.assertEqual(calls[1].args[-1], "http://127.0.0.1:9988/a2a/notifications")
        with self.assertRaises(plugin.ledger.Refusal) as err:
            self.db.receive(
                sign(calls[1].args[1], event(first)),
                event(first),
                self.runtime.secrets(),
            )
        self.assertEqual(err.exception.status, 401)
        self.receive(second)
        self.receive(first)
        saved = plugin.Ledger(self.home).pending()
        self.assertEqual(
            [(r["id"], r["agent"], r["session"]) for r in saved],
            [(first, "researcher", "A"), (second, "reviewer", "B")],
        )

    def test_uncertain_retry_survives_restart(self):
        self.call.side_effect = TimeoutError()
        result = self.ask()
        key = result["request_id"]
        self.assertEqual(result["status"], "uncertain")
        first = self.call.call_args
        self.runtime.ledger = plugin.Ledger(self.home)
        self.assertIn("error", self.ask("changed", retry_id=key))
        self.ctx.session_id = "B"
        self.assertIn("error", self.ask("", retry_id=key))
        self.ctx.session_id = "A"
        self.assertIn(
            "error", plugin.delegate_async(self.ctx, "reviewer", retry_id=key)
        )
        self.ask("", retry_id=key)
        self.assertEqual(first, self.call.call_args)
        self.ctx.services.settings["callback_base_url"] = "https://changed.org"
        self.assertIn("error", self.ask("", retry_id=key))
        self.assertEqual(self.call.call_count, 2)
        self.receive(key)
        self.assertIsNone(self.receive(key))

    def test_replay_and_expiry(self):
        key = self.ask()["request_id"]
        with self.db.open() as db:
            self.assertNotIn(
                "test-agent-token",
                str(dict(db.execute("SELECT * FROM requests").fetchone())),
            )
        self.receive(key)
        self.db.finish(key, "delivered")
        self.assertIsNone(self.receive(key))
        with self.assertRaises(plugin.ledger.Refusal) as err:
            self.receive(key, summary="different")
        self.assertEqual(err.exception.status, 409)
        with patch.object(time, "time", return_value=time.time() + 86401):
            with self.assertRaises(plugin.ledger.Refusal) as err:
                self.receive(key)
            self.assertEqual(err.exception.status, 401)
            self.db.expire()
        self.assertEqual(self.db.pending(), [])

    def test_failed_retry_cannot_cancel_a_prior_dispatch(self):
        self.call.side_effect = plugin.discovery.DiscoveryError()
        self.assertIn("error", self.ask())
        self.call.side_effect = TimeoutError()
        key = self.ask()["request_id"]
        self.call.side_effect = None
        self.call.return_value = ("rejected", None)
        self.assertEqual(self.ask("", retry_id=key)["status"], "uncertain")
        self.receive(key)
        self.assertEqual(self.db.pending()[0]["id"], key)

    def test_no_credential_in_report(self):
        key = self.ask()["request_id"]
        with self.assertRaises(plugin.ledger.Refusal):
            self.receive(key, summary=self.call.call_args.args[1])
        self.assertFalse(self.db.pending())

    def test_protocol_examples(self):
        import re

        text = Path(__file__).resolve().parents[1].joinpath("PROTOCOL.md").read_text()
        blocks = re.findall(r"```json\n(.*?)\n```", text, re.S)
        send, ack, callback = map(json.loads, blocks)
        self.assertIn(sign("example-shared-secret", blocks[2].encode()), text)
        key = send["params"]["message"]["contextId"]
        sent = plugin.transport.request(
            key,
            '{"task":"Why did the nightly backup fail?"}',
            "https://gateway.example.org/a2a/notifications",
        )
        self.assertEqual({**sent, "id": send["id"]}, send)
        self.assertEqual(ack["id"], send["id"])
        self.assertEqual(
            plugin.ledger.parse_report(callback)[:2], (key, ack["result"]["task"]["id"])
        )

    def test_early_report_beats_timeout(self):
        def early(*args):
            self.receive(args[2])
            raise TimeoutError()

        self.call.side_effect = early
        result = self.ask()
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(self.db.pending()[0]["id"], result["request_id"])

    def test_follow_up(self):
        key = self.ask()["request_id"]
        self.assertIn("error", self.ask(follow_up_to=key))
        self.receive(key, state="TASK_STATE_INPUT_REQUIRED", question="Which host?")
        self.db.finish(key, "delivered")
        self.ctx.session_id = "B"
        self.assertIn("error", self.ask(follow_up_to=key))
        self.ctx.session_id = "A"
        self.assertIn(
            "error",
            plugin.delegate_async(self.ctx, "reviewer", "host A", follow_up_to=key),
        )
        result = self.ask("host A", follow_up_to=key)
        self.assertNotEqual(result["request_id"], key)
        self.assertEqual(
            json.loads(self.call.call_args.args[3]),
            {"task": "host A", "follow_up_to": key},
        )
        self.assertEqual(
            self.call.call_args_list[0].args[1], self.call.call_args.args[1]
        )

    def test_rejected_task_cannot_receive_a_reply(self):
        self.call.side_effect = None
        self.call.return_value = ("rejected", None)
        result = self.ask()
        self.assertEqual(result["status"], "rejected")
        with self.assertRaises(plugin.ledger.Refusal):
            self.receive(result["request_id"])

    def test_task_identity_and_report_validation(self):
        self.call.side_effect = None
        self.call.return_value = ("accepted", "remote-id")
        key = self.ask()["request_id"]
        with self.assertRaises(plugin.ledger.Refusal) as err:
            self.receive(key)
        self.assertEqual(err.exception.status, 409)
        for wrong in (
            {"session_id": "B"},
            {"summary": "x" * 8200},
            {"state": "TASK_STATE_INPUT_REQUIRED"},
            {"question": "why?"},
            {"evidence": "wrong"},
            {"state": "TASK_STATE_WORKING"},
        ):
            with self.assertRaises(plugin.ledger.Refusal) as err:
                self.receive(key, task_id="remote-id", **wrong)
            self.assertEqual(err.exception.status, 400)
        self.receive(key, task_id="remote-id", state="TASK_STATE_FAILED")
        self.assertEqual(
            json.loads(self.db.pending()[0]["report"])["outcome"], "failed"
        )

    @patch.object(delivery, "connect")
    @patch.object(delivery.subprocess, "check_output")
    @patch.object(delivery, "rpc")
    def test_matching_admission_and_replay(self, rpc, attach, connect):
        key = self.ask()["request_id"]
        self.receive(key)
        row = self.db.pending()[0]
        attach.return_value = json.dumps(
            {
                "url": "ws://127.0.0.1/api/ws",
                "protocols": ["sample"],
                "endpoint": {"profile_id": str(self.home)},
            }
        )
        ref = {"session_id": "A", "profile_id": str(self.home)}
        receipt = {"ref": ref, "admission_id": "saved", "status": "queued"}
        rpc.side_effect = [
            {"session_id": "B"},
            ref,
            dict(receipt, ref={}),
            ref,
            receipt,
        ]
        with self.assertRaises(delivery.UnreachableSession):
            delivery.submit(self.home, row)
        self.assertEqual(rpc.call_count, 1)
        with self.assertRaises(RuntimeError):
            delivery.submit(self.home, row)
        first = rpc.call_args
        delivery.submit(self.home, row)
        self.assertEqual(first, rpc.call_args)
        self.assertEqual(first.kwargs["submission_id"], "a2a-async-" + key)
        self.assertTrue(first.kwargs["queued"] and first.kwargs["automatic"])


def sign(secret, body):
    return "sha256=" + hmac.new(secret.encode(), body, "sha256").hexdigest()


def event(key, task_id=None, state="TASK_STATE_COMPLETED", **data):
    return json.dumps(
        {
            "task": {
                "id": task_id or key,
                "contextId": key,
                "status": {
                    "state": state,
                    "message": {
                        "role": "ROLE_AGENT",
                        "messageId": "msg-1",
                        "parts": [
                            {"data": {"summary": "done", "evidence": [], **data}}
                        ],
                    },
                },
            }
        }
    ).encode()


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_round_trip(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        ledger = plugin.Ledger(Path(tmp))
        accepted = []
        runtime = SimpleNamespace(
            ledger=ledger,
            wake=accepted.append,
            secrets=lambda: {"agent": "sample-shared-secret"},
        )
        listener = await self.enterAsyncContext(
            TestServer(plugin.transport.receiver(runtime))
        )
        callback = str(listener.make_url(plugin.transport.PATH))
        seen = []

        async def card(req):
            return web.json_response(
                {
                    "capabilities": {"pushNotifications": True},
                    "supportedInterfaces": [
                        {
                            "protocolBinding": "JSONRPC",
                            "protocolVersion": "1.0",
                            "url": origin + "/a2a",
                        }
                    ],
                }
            )

        async def rpc(req):
            msg = await req.json()
            seen.append((req.headers, msg))
            key = msg["params"]["message"]["contextId"]
            return web.json_response(
                {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "result": {
                        "task": {
                            "id": key,
                            "contextId": key,
                            "status": {"state": "TASK_STATE_WORKING"},
                        }
                    },
                }
            )

        app = web.Application()
        app.router.add_get("/.well-known/agent-card.json", card)
        app.router.add_post("/a2a", rpc)
        peer = await self.enterAsyncContext(TestServer(app))
        origin = str(peer.make_url("/")).rstrip("/")
        key, message = ledger.prepare(
            "agent", origin, callback, "local-private-chat", "inspect", "", ""
        )
        status, remote_id = await asyncio.to_thread(
            plugin.transport.send,
            origin,
            "sample-shared-secret",
            key,
            message,
            callback,
        )
        self.assertEqual((status, remote_id), ("accepted", key))
        ledger.sent(key, status, remote_id)
        headers, msg = seen[0]
        self.assertEqual(headers["Authorization"], "Bearer sample-shared-secret")
        self.assertEqual(headers["A2A-Version"], "1.0")
        self.assertEqual(msg["method"], "SendMessage")
        self.assertNotIn("local-private-chat", json.dumps(msg))
        self.assertEqual(
            msg["params"]["configuration"],
            {
                "returnImmediately": True,
                "taskPushNotificationConfig": {
                    "url": callback,
                },
            },
        )
        self.assertNotIn("sample-shared-secret", json.dumps(msg))
        async with ClientSession() as client:

            async def post(body, signature=None, ctype="application/a2a+json"):
                headers = {"Content-Type": ctype}
                if signature != "":
                    headers["X-A2A-Signature"] = signature or sign(
                        "sample-shared-secret", body
                    )
                async with client.post(callback, headers=headers, data=body) as resp:
                    return resp.status

            self.assertEqual(await post(event(key), ""), 401)
            self.assertEqual(await post(event(key), sign("wrong", event(key))), 401)
            self.assertEqual(
                await post(event(key) + b" ", sign("sample-shared-secret", event(key))),
                401,
            )
            self.assertEqual(await post(event(key), ctype="application/json"), 415)
            self.assertEqual(await post(b"x" * 17000), 413)
            self.assertEqual(await post(b"{"), 400)
            self.assertEqual(await post(event(key)), 202)
            self.assertEqual(await post(event(key)), 200)
            self.assertEqual(await post(event(key, summary="changed")), 409)
        self.assertEqual(accepted, [key])
        self.assertEqual(
            plugin.Ledger(Path(tmp)).pending()[0]["session"], "local-private-chat"
        )

    async def test_card_security(self):
        for url, push in (
            ("https://other.example.org/a2a", True),
            ("https://agent.example.org/a2a", False),
        ):
            with self.assertRaises(plugin.discovery.DiscoveryError):
                plugin.discovery.endpoint(
                    "https://agent.example.org",
                    {
                        "capabilities": {"pushNotifications": push},
                        "supportedInterfaces": [
                            {
                                "protocolBinding": "JSONRPC",
                                "protocolVersion": "1.0",
                                "url": url,
                            }
                        ],
                    },
                )
