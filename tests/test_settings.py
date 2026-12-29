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
        self.other["callback_base_url"] = "http://127.0.0.1:9999"
        env = {"HERMES_HOME": tmp.name, "BOT_A2A_BEARER": "private-value-managed"}
        self.other["token"] = "private-value-pasted"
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
        self.assertEqual(
            [row["token_status"] for row in saved["agents"]], ["managed", "saved"]
        )
        self.assertNotIn("token", saved["agents"][0])
        self.assertNotIn("bearer_env", saved["agents"][1])
        self.assertEqual(
            plugin_api.hermes.load_env(), {"OTHER_TEST_A2A_BEARER": self.other["token"]}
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
        self.assertEqual(expanded["agents"][0]["token"], "private-value-managed")
        self.assertEqual(cfg["platforms"], {"api_server": {"enabled": True}})
        self.assertEqual(list(cfg["a2a_agents"]), ["external"])
        self.assertEqual(self.save([])["agents"], [])

    def test_short_names_are_for_agent_tunnels_only(self):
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

    def test_token_status_and_managed_protection(self):
        def status(name):
            r = self.client.post("/token-status", json={"agent": name})
            self.assertNotIn("private-value-", r.text)
            return r.json()

        self.assertEqual(status("bot"), {"status": "managed"})
        self.assertEqual(status("other.test"), {"status": "missing"})
        self.save([{**self.bot, "token": "private-value-replace"}], 409)
        self.assertEqual(plugin_api.hermes.load_env(), {})
        self.save([self.other])
        self.assertEqual(status("other-test"), {"status": "saved"})
        self.assertEqual(
            self.client.post("/token-status", json={"agent": "a/b"}).status_code, 409
        )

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
            self.assertEqual(
                self.client.post("/token-status", json={"agent": "bot"}).status_code,
                409,
            )
            self.save([self.bot], 409)
