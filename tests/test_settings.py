import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dashboard import plugin_api


def agent(name):
    return {
        "agent": name,
        "url": "https://agent.example.org",
        "callback_url": f"/webhooks/{name}-result",
        "bearer_env": "BEARER_" + name.upper().replace(".", "_"),
        "signing_env": "SIGN_" + name.upper().replace(".", "_"),
    }


class SettingsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.path = self.home / "config.yaml"
        self.path.write_text("""plugins:
  enabled: [platforms/a2a, hermes-a2a-async]
  entries:
    hermes-a2a-async:
      settings:
        peers: [{agent: bot, route: bot-result}]
platforms:
  api_server: {enabled: true}
platform_toolsets:
  cli: [terminal, a2a]
  telegram: [skills]
a2a_agents:
  external: {url: 'https://example.org'}
""")
        self.bot, self.other = agent("bot"), agent("other.test")
        self.other["callback_url"] = "http://127.0.0.1:9999/webhooks/second.result"
        env = {"HERMES_HOME": tmp.name}
        for row in (self.bot, self.other):
            for key in ("bearer_env", "signing_env"):
                env[row[key]] = "private-value-" + row[key]
        self.enterContext(patch.dict(os.environ, env))
        app = FastAPI()
        app.include_router(plugin_api.router)
        self.client = self.enterContext(TestClient(app))
        self.version = self.client.get("/agents").json()["revision"]

    def save(self, rows, status=200):
        before = self.path.read_bytes()
        result = self.client.put(
            "/agents", json={"agents": rows, "revision": self.version}
        )
        self.assertEqual(result.status_code, status, result.text)
        self.assertNotIn("private-value-", result.text)
        if status != 200:
            self.assertEqual(self.path.read_bytes(), before)
        else:
            self.version = result.json()["revision"]
        return result.json()

    def test_round_trip_through_hermes(self):
        self.assertEqual(
            self.client.get("/agents").json()["agents"][0]["route"], "bot-result"
        )
        saved = self.save([self.bot, self.other])
        self.assertEqual(self.client.get("/agents").json(), saved)
        self.assertEqual(saved["agents"][1]["route"], "second.result")
        self.assertNotIn("private-value-", self.path.read_text())
        store = plugin_api.ConfigStore.active()
        cfg = store.read("raw")
        self.assertEqual(
            cfg["platform_toolsets"],
            {"cli": ["terminal", "a2a", plugin_api.PLUGIN], "telegram": ["skills"]},
        )
        self.assertTrue(cfg["platforms"]["api_server"]["enabled"])
        extra = cfg["platforms"]["webhook"]["extra"]
        self.assertEqual((extra["host"], extra["port"]), ("127.0.0.1", 8644))
        self.assertEqual(
            extra["routes"]["bot-result"],
            {
                "prompt": "{__raw__}",
                "signature": "generic",
                "secret": "${SIGN_BOT}",
                "deliver": "log",
                "toolsets": [],
            },
        )
        self.assertEqual(
            cfg["a2a_agents"]["bot"]["auth"],
            {"type": "bearer", "token": "${BEARER_BOT}"},
        )
        self.assertEqual(
            store.read("effective")["a2a_agents"]["bot"]["auth"]["token"],
            "private-value-BEARER_BOT",
        )
        self.save([{**self.other, "callback_url": "/webhooks/new"}])
        cfg = store.read("raw")
        self.assertEqual(set(cfg["a2a_agents"]), {"external", "other.test"})
        self.assertEqual(list(cfg["platforms"]["webhook"]["extra"]["routes"]), ["new"])
        self.save([])
        cfg = store.read("raw")
        self.assertEqual(set(cfg["a2a_agents"]), {"external"})
        self.assertFalse(cfg["platforms"]["webhook"]["extra"]["routes"])

    def test_reject_unsafe_or_ambiguous_rows(self):
        for change in (
            {"agent": "external"},
            {"agent": "bot"},
            {"callback_url": "https://elsewhere.example.org/webhooks/bot-result"},
            {"callback_url": "https://example.org/a"},
            {"callback_url": "//example.org/webhooks/b"},
            {"callback_url": "https://example.org/webhooks/b?key=private"},
            {"url": "https://name:pass@example.org"},
            {"url": "http://example.org"},
            {"url": "https://example.org/path"},
            {"url": "https://${SECRET}"},
            {"signing_env": "${UNSET}"},
            {"bearer_env": "SIGN_BOT"},
            {"agent": "../bad"},
            {"signing_env": "UNKNOWN_ASYNC_SECRET"},
            {"other": True},
        ):
            with self.subTest(change=change):
                self.save([self.bot, {**self.other, **change}], 409)

    def test_no_overwrite_on_stale_or_external_edits(self):
        self.path.write_text(self.path.read_text() + "other: true\n")
        self.save([self.bot], 409)
        self.version = self.client.get("/agents").json()["revision"]
        self.save([self.bot])
        self.path.write_text(
            self.path.read_text().replace("${SIGN_BOT}", "private-value-literal")
        )
        result = self.client.get("/agents")
        self.assertEqual(result.status_code, 409)
        self.assertNotIn("private-value", result.text)
        self.save([], 409)

    def test_existing_listener_and_unrelated_routes(self):
        store = plugin_api.ConfigStore.active()
        store.set_key(
            "platforms.webhook",
            {
                "enabled": True,
                "extra": {
                    "host": "127.0.0.1",
                    "port": 8989,
                    "routes": {"taken": {"secret": "private-value-static"}},
                },
            },
        )
        self.version = self.client.get("/agents").json()["revision"]
        self.save([{**self.bot, "callback_url": "/webhooks/taken"}], 409)
        (self.home / "webhook_subscriptions.json").write_text(
            json.dumps({"dynamic": {}})
        )
        self.save([{**self.bot, "callback_url": "/webhooks/dynamic"}], 409)
        self.save([self.bot])
        self.save([])
        extra = store.read("raw")["platforms"]["webhook"]["extra"]
        self.assertEqual(extra["port"], 8989)
        self.assertEqual(extra["routes"], {"taken": {"secret": "private-value-static"}})

    def test_default_profile_only(self):
        with patch.object(
            plugin_api, "get_default_hermes_root", return_value=self.home.parent
        ):
            self.assertEqual(self.client.get("/agents").status_code, 409)
            self.save([self.bot], 409)
