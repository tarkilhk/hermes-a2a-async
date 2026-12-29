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
        "callback_base_url": "",
        "bearer_env": "BEARER_" + name.upper().replace(".", "_"),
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
        self.other["callback_base_url"] = "http://127.0.0.1:9999"
        env = {"HERMES_HOME": tmp.name}
        for row in (self.bot, self.other):
            env[row["bearer_env"]] = "private-value-" + row["bearer_env"]
        self.enterContext(patch.dict(os.environ, env))
        app = FastAPI()
        app.include_router(plugin_api.router)
        self.client = self.enterContext(TestClient(app))
        self.version = self.client.get("/agents").json()["revision"]

    def save(self, rows, status=200):
        before = self.path.read_bytes()
        result = self.client.put(
            "/agents",
            json={
                "agents": rows,
                "revision": self.version,
                "callback_base_url": "https://gateway.example.org",
            },
        )
        self.assertEqual(result.status_code, status, result.text)
        self.assertNotIn("private-value-", result.text)
        if status != 200:
            self.assertEqual(self.path.read_bytes(), before)
        else:
            self.version = result.json()["revision"]
        return result.json()

    def test_round_trip(self):
        self.assertEqual(self.client.get("/agents").json()["agents"], [])
        saved = self.save([self.bot, self.other])
        self.assertEqual(saved, self.client.get("/agents").json())
        self.assertEqual(saved["agents"], [self.bot, self.other])
        self.assertEqual(saved["callback_base_url"], "https://gateway.example.org")
        self.assertNotIn("private-value-", self.path.read_text())
        cfg = plugin_api.ConfigStore.active().read("raw")
        self.assertEqual(
            cfg["platform_toolsets"],
            {"cli": ["terminal", "a2a", plugin_api.PLUGIN], "telegram": ["skills"]},
        )
        entries = cfg["plugins"]["entries"][plugin_api.PLUGIN]["settings"]
        self.assertEqual(entries["agents"][0]["token"], "${BEARER_BOT}")
        expanded = plugin_api.ConfigStore.active().read("merged")["plugins"]["entries"][
            plugin_api.PLUGIN
        ]["settings"]
        self.assertEqual(expanded["agents"][0]["token"], "private-value-BEARER_BOT")
        self.assertEqual(cfg["platforms"], {"api_server": {"enabled": True}})
        self.assertEqual(list(cfg["a2a_agents"]), ["external"])
        self.assertEqual(self.save([])["agents"], [])

    def test_short_names_are_for_agent_tunnels_only(self):
        row = {**self.bot, "url": "http://researcher:9000"}
        self.assertEqual(self.save([row])["agents"], [row])
        self.save([{**row, "callback_base_url": row["url"]}], 409)
        self.save([{**row, "url": "http://researcher"}], 409)

    def test_invalid_fields(self):
        for change in (
            {"agent": "bot"},
            {"agent": "../bad"},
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

    def test_stale_edit(self):
        self.path.write_text(self.path.read_text() + "other: true\n")
        self.save([self.bot], 409)

    def test_default_profile_only(self):
        with patch.object(
            plugin_api, "get_default_hermes_root", return_value=self.home.parent
        ):
            self.assertEqual(self.client.get("/agents").status_code, 409)
            self.save([self.bot], 409)
