import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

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
            settings={"agent": "researcher", "route": "results"},
            tools=MagicMock(),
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
        self.db = plugin._active[self.home].ledger
        self.call = services.tools.call
        self.call.side_effect = lambda name, args: (
            f"[researcher · context {args['context_id']} · working]\nOK"
        )

    def tearDown(self):
        for coro in self.spawned:
            coro.close()

    def ask(self, task="check", **kw):
        return plugin.delegate_async(self.ctx, "researcher", task, **kw)

    def event(self, key, **updates):
        report = {
            "context_id": key,
            "outcome": "completed",
            "summary": "done",
            "evidence": ["sample"],
        }
        report.update(updates)
        return SimpleNamespace(
            text=json.dumps(report),
            source_view={"platform": "webhook", "user_id": "webhook:results"},
        )

    def test_retry_reuses_request_without_allowing_changes(self):
        self.call.side_effect = TimeoutError()
        result = self.ask()
        self.assertEqual(result["status"], "uncertain")
        first = self.call.call_args
        key = result["request_id"]
        self.assertIn("error", self.ask("different", retry_id=key))
        self.ctx.session_id = "B"
        self.assertIn("error", self.ask("", retry_id=key))
        self.ctx.session_id = "A"
        self.ask("", retry_id=key)
        self.assertEqual(first, self.call.call_args)
        self.assertEqual(self.call.call_count, 2)

    def test_unauthorized_peer_or_surface(self):
        self.assertIn("error", plugin.delegate_async(self.ctx, "https://example.com", "task"))
        self.ctx.session.platform = "discord"
        self.assertIn("error", self.ask())
        self.call.assert_not_called()

    def test_route_and_payload_filtering(self):
        key = self.ask()["request_id"]
        for bad in ({"platform": "other"}, {"user_id": "webhook:another"}):
            event = self.event(key)
            event.source_view.update(bad)
            self.assertIsNone(plugin.on_report(self.ctx, event))
        for event in [
            self.event("unknown"),
            self.event(key, session_id="B"),
            self.event(key, evidence="x"),
            self.event(key, outcome="needs_input"),
            self.event(key, summary="x" * 8200),
        ]:
            self.assertIsInstance(plugin.on_report(self.ctx, event), plugin.Skip)
        self.assertEqual(self.db.pending(), [])
        self.assertFalse(self.spawned)

    def test_report_can_arrive_before_send_returns(self):
        def early(name, args):
            plugin.on_report(self.ctx, self.event(args["context_id"]))
            return f"[researcher · context {args['context_id']} · working]\nOK"

        self.call.side_effect = early
        key = self.ask()["request_id"]
        plugin.on_report(self.ctx, self.event(key, summary="conflict"))
        saved = plugin.Ledger(self.home).pending()[0]
        self.assertEqual(json.loads(saved["report"])["summary"], "done")
        self.assertEqual(saved["session"], "A")
        self.assertEqual(len(self.spawned), 1)

    def test_follow_up(self):
        key = self.ask()["request_id"]
        self.assertIn("error", self.ask(follow_up_to=key))
        plugin.on_report(self.ctx, self.event(key, outcome="needs_input", question="Which host?"))
        self.db.finish(key, "delivered")
        plugin.on_report(self.ctx, self.event(key))
        self.assertFalse(self.db.pending())
        self.ctx.session_id = "B"
        self.assertIn("error", self.ask(follow_up_to=key))
        self.ctx.session_id = "A"
        result = self.ask("host A", follow_up_to=key)
        self.assertNotEqual(result["request_id"], key)
        self.assertEqual(
            json.loads(self.call.call_args.args[1]["message"]),
            {"task": "host A", "follow_up_to": key},
        )

    def test_rejection(self):
        self.call.side_effect = None
        self.call.return_value = "Peer 'researcher' returned an error: invalid request"
        result = self.ask()
        self.assertEqual(result["status"], "rejected")
        plugin.on_report(self.ctx, self.event(result["request_id"]))
        self.assertFalse(self.db.pending())

    @patch.object(delivery, "connect")
    @patch.object(delivery.subprocess, "check_output")
    @patch.object(delivery, "rpc")
    def test_matching_admission_and_replay(self, rpc, attach, connect):
        key = self.ask()["request_id"]
        plugin.on_report(self.ctx, self.event(key))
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
        rpc.side_effect = [{"session_id": "B"}, ref, dict(receipt, ref={}), ref, receipt]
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
