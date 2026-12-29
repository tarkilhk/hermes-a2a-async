import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dashboard import plugin_api


def agent(name):
    return {
        "agent": name,
        "url": "https://agent.example.org",
        "token": "",
    }


class SettingsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.path = self.home / "config.yaml"
        self.path.write_text("""plugins:
  enabled: [platforms/a2a, hermes-a2a-async]
platforms:
  api_server: {enabled: true}
platform_toolsets:
  cli: [terminal, a2a]
  telegram: [skills]
a2a_agents:
  external: {url: 'https://example.org'}
""")
        self.bot, self.other = agent("bot"), agent("other.test")
        env = {"HERMES_HOME": tmp.name, "BOT_A2A_BEARER": "private-value-inherited"}
        self.bot["token"] = "private-value-local"
        self.other["token"] = "private-value-pasted"
        self.enterContext(patch.dict(os.environ, env))
        app = FastAPI()
        app.include_router(plugin_api.router)
        self.client = self.enterContext(TestClient(app))
        self.version = self.client.get("/agents").json()["revision"]

    def save(self, rows, status=200, *, base="https://gateway.example.org"):
        before = self.path.read_bytes()
        result = self.client.put(
            "/agents",
            json={
                "agents": rows,
                "revision": self.version,
                "callback_base_url": base,
            },
        )
        self.assertEqual(result.status_code, status, result.text)
        self.assertNotIn("private-value-", result.text)
        if status != 200:
            self.assertEqual(self.path.read_bytes(), before)
        else:
            self.version = result.json()["revision"]
        return result.json()

    def test_connection_uses_saved_secret_and_tunnel_without_sending_a_task(self):
        row = {**self.bot, "url": "http://researcher:9000"}
        self.save([row])
        before = self.path.read_bytes()
        card = {
            "capabilities": {"pushNotifications": True},
            "supportedInterfaces": [
                {
                    "protocolBinding": "JSONRPC",
                    "protocolVersion": "1.0",
                    "url": "http://127.0.0.1:9000/a2a",
                }
            ],
        }
        with (
            patch.object(
                plugin_api.discovery.socket,
                "getaddrinfo",
                return_value=[(2, 1, 6, "", ("127.0.0.1", 9000))],
            ),
            patch.object(
                httpx.HTTPTransport,
                "handle_request",
                return_value=httpx.Response(
                    200, stream=httpx.ByteStream(json.dumps(card).encode())
                ),
            ) as outbound,
        ):
            response = self.client.post("/agents/test", json={**row, "token": ""})
            self.assertTrue(response.json()["ok"], response.text)
            self.assertNotIn("private-value-", response.text)
            outbound.assert_called_once()
            request = outbound.call_args.args[0]
            self.assertEqual(request.method, "GET")
            self.assertEqual(
                str(request.url), "http://127.0.0.1:9000/.well-known/agent-card.json"
            )
            self.assertEqual(request.headers["Authorization"], "Bearer " + row["token"])
            for change in (
                {"url": "https://different.example.org"},
                {"agent": "other"},
            ):
                rejected = self.client.post(
                    "/agents/test", json={**row, "token": "", **change}
                )
                self.assertEqual(rejected.status_code, 409)
            outbound.assert_called_once()
        self.assertEqual(self.path.read_bytes(), before)

    def test_connection_before_save_is_read_only_and_errors_are_sanitized(self):
        before = self.path.read_bytes()
        for status, body, reason in [
            (403, b"private-value-echo", "shared secret"),
            (302, b"", "302"),
            (200, b"private-value-error", "valid A2A"),
            (
                200,
                b'{"capabilities":{"pushNotifications":false}}',
                "push notifications",
            ),
        ]:
            with (
                self.subTest(status=status, reason=reason),
                patch.object(
                    httpx.HTTPTransport,
                    "handle_request",
                    return_value=httpx.Response(
                        status,
                        headers={"Location": "https://other.example.org"},
                        stream=httpx.ByteStream(body),
                    ),
                ) as outbound,
            ):
                response = self.client.post("/agents/test", json=self.bot)
                self.assertFalse(response.json()["ok"])
                self.assertIn(reason, response.json()["message"])
                self.assertNotIn("private-value-", response.text)
                outbound.assert_called_once()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(plugin_api.hermes.load_env(), {})

    def test_round_trip(self):
        self.assertEqual(self.client.get("/agents").json()["agents"], [])
        saved = self.save([self.bot, self.other])
        self.assertEqual(saved, self.client.get("/agents").json())
        self.assertTrue(all(row["has_secret"] for row in saved["agents"]))
        self.assertNotIn("token", saved["agents"][0])
        self.assertNotIn("bearer_env", saved["agents"][1])
        self.assertEqual(
            plugin_api.hermes.load_env(),
            {
                "BOT_A2A_BEARER": self.bot["token"],
                "OTHER_TEST_A2A_BEARER": self.other["token"],
            },
        )
        self.assertEqual(saved["callback_base_url"], "https://gateway.example.org")
        self.assertNotIn("private-value-", self.path.read_text())
        cfg = plugin_api.ConfigStore.active().read("raw")
        self.assertEqual(
            cfg["platform_toolsets"],
            {"cli": ["terminal", "a2a", plugin_api.PLUGIN], "telegram": ["skills"]},
        )
        entries = cfg["plugins"]["entries"][plugin_api.PLUGIN]["settings"]
        self.assertEqual(entries["agents"][0]["token"], "${BOT_A2A_BEARER}")
        expanded = plugin_api.ConfigStore.active().read("merged")["plugins"]["entries"][
            plugin_api.PLUGIN
        ]["settings"]
        self.assertEqual(expanded["agents"][0]["token"], self.bot["token"])
        self.assertEqual(cfg["platforms"], {"api_server": {"enabled": True}})
        self.assertEqual(list(cfg["a2a_agents"]), ["external"])
        self.assertEqual(self.save([])["agents"], [])

    def test_callback_and_agent_origins(self):
        for base in (
            "http://gateway.lan",
            "http://192.0.2.1:8644",
            "https://gateway.lan",
        ):
            self.assertEqual(
                self.save([self.bot], base=base)["callback_base_url"], base
            )
        for base in (
            "ftp://gateway.lan",
            "http://gateway.lan/",
            "http://gateway.lan:0",
        ):
            self.save([self.bot], 409, base=base)
        row = {**self.bot, "url": "http://researcher:9000"}
        self.assertEqual(self.save([row])["agents"][0]["url"], row["url"])
        self.save([{**row, "callback_base_url": row["url"]}], 409)
        self.save([{**row, "url": "http://researcher"}], 409)

    def test_invalid_fields(self):
        for change in (
            {"agent": "bot"},
            {"agent": "../bad"},
            {"agent": "BOT"},
            {"token": "private-value-\ninvalid"},
            {"token": "x" * 15},
            {"token": "x" * 513},
            {"token": "private-value-invalid!"},
            {"token": "${OTHER}"},
            {"token": ""},
            {"bearer_env": "BEARER_BOT"},
            {"bearer_env": "${VALUE}"},
            {"url": "https://name:pass@example.org"},
            {"url": "http://example.org"},
            {"url": "https://example.org/path"},
            {"callback_base_url": "https://example.org?secret"},
            {"url": "https://${SECRET}"},
            {"other": True},
        ):
            with self.subTest(change=change):
                self.save([self.bot, {**self.other, **change}], 409)

    def test_inherited_secret_never_locks_or_supplies_the_field(self):
        self.save([agent("bot")], 409)
        self.save([self.bot])
        os.environ["BOT_A2A_BEARER"] = "private-value-stale"
        self.save([agent("bot")])
        self.assertEqual(
            plugin_api.hermes.load_env()["BOT_A2A_BEARER"], self.bot["token"]
        )
        self.save([{**self.bot, "token": "private-value-replacement"}])
        self.assertEqual(
            plugin_api.hermes.load_env()["BOT_A2A_BEARER"], "private-value-replacement"
        )
        self.save([])
        self.save([agent("bot")], 409)

    def test_edit_rotate_and_remove(self):
        self.save([self.other])
        key = "OTHER_TEST_A2A_BEARER"
        self.save([{**self.other, "token": "", "url": "https://next.example.org"}])
        self.assertEqual(plugin_api.hermes.load_env()[key], self.other["token"])
        self.save([{**self.other, "token": "private-value-new"}])
        self.assertEqual(plugin_api.hermes.load_env()[key], "private-value-new")
        self.assertNotIn("private-value-", self.path.read_text())
        self.save([])
        self.assertEqual(plugin_api.hermes.load_env()[key], "private-value-new")

    def test_refusal_and_rollback(self):
        with patch.object(
            plugin_api.hermes,
            "require_env_writable",
            side_effect=ValueError("private-value-failed"),
        ):
            self.save([self.other], 409)
        self.assertEqual(plugin_api.hermes.load_env(), {})
        self.save([self.other])
        with patch.object(
            plugin_api.ConfigStore,
            "patch_keys",
            side_effect=OSError("private-value-refused"),
        ):
            self.save(
                [
                    {**self.other, "token": "private-value-new"},
                    {**agent("new"), "token": "private-value-third"},
                ],
                409,
            )
        self.assertEqual(
            plugin_api.hermes.load_env(), {"OTHER_TEST_A2A_BEARER": self.other["token"]}
        )

    def test_name_collision_before_writes(self):
        self.save([self.other, {**self.other, "agent": "other-test"}], 409)
        self.assertEqual(plugin_api.hermes.load_env(), {})

    def test_stale_edit(self):
        self.path.write_text(self.path.read_text() + "other: true\n")
        self.save([self.other], 409)
        self.assertEqual(plugin_api.hermes.load_env(), {})

    def test_default_profile_only(self):
        with patch.object(
            plugin_api, "get_default_hermes_root", return_value=self.home.parent
        ):
            self.assertEqual(self.client.get("/agents").status_code, 409)
            self.save([self.bot], 409)
