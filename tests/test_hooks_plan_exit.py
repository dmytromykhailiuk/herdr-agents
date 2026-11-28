import json
import subprocess
import sys
import time
import unittest

from _base import LIB, REPO, IsolatedTestCase, Result

sys.path.insert(0, str(LIB))
from herdragent.hooks import plan_exit


class PreExitPlanTest(IsolatedTestCase):
    TOOL_INPUT = {"plan": "The plan was approved in the planner's tab: /r/.agent-session/s1/t/plan.md"}

    def setUp(self):
        super().setUp()
        self.marker = self.state_dir / "plan-approvals" / "s1.json"

    def hook(self, payload=None, env=None, raw=None):
        if raw is None:
            payload = payload if payload is not None else {
                "session_id": "s1", "tool_name": "ExitPlanMode", "permission_mode": "plan",
                "hook_event_name": "PreToolUse", "tool_input": dict(self.TOOL_INPUT)}
            raw = json.dumps(payload)
        code = (f"import sys; sys.path.insert(0, {str(LIB)!r}); from herdragent.hooks import plan_exit; "
                "sys.exit(plan_exit.main([]))")
        proc = subprocess.run([sys.executable, "-c", code], input=raw, capture_output=True, text=True, timeout=30,
                              env=env if env is not None else self.herdr_env())
        r = Result(proc)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def write(self, at=None, plan_path="/r/.agent-session/s1/t/plan.md", sid="s1"):
        return plan_exit.write_marker(sid, plan_path, env=self.env, now=time.time() if at is None else at)

    def test_fresh_marker_allows_with_unchanged_input(self):
        path = self.write()
        self.assertEqual(path, self.marker)
        out = self.hook().json()["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "PreToolUse")
        self.assertEqual(out["permissionDecision"], "allow")
        self.assertIn("updatedInput", out)
        self.assertEqual(out["updatedInput"], self.TOOL_INPUT)
        self.assertIn("/r/.agent-session/s1/t/plan.md", out["permissionDecisionReason"])

    def test_marker_is_one_time(self):
        self.write()
        self.assertTrue(self.hook().stdout)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.hook().stdout, "")

    def test_stale_marker_refused_and_removed(self):
        self.write(at=time.time() - plan_exit.MARKER_TTL_S - 5)
        self.assertEqual(self.hook().stdout, "")
        self.assertFalse(self.marker.exists())

    def test_future_marker_refused(self):
        self.write(at=time.time() + 3600)
        self.assertEqual(self.hook().stdout, "")

    def test_missing_marker_and_other_session(self):
        self.assertEqual(self.hook().stdout, "")
        self.write(sid="other")
        self.assertEqual(self.hook().stdout, "")
        self.assertTrue((self.state_dir / "plan-approvals" / "other.json").exists())

    def test_corrupt_marker_refused_and_removed(self):
        for content in ("not json", "[]", json.dumps({"plan_path": 5, "at": time.time()}),
                        json.dumps({"plan_path": "/p", "at": "now"}), json.dumps({"plan_path": "/p", "at": True})):
            with self.subTest(content):
                self.marker.parent.mkdir(parents=True, exist_ok=True)
                self.marker.write_text(content)
                self.assertEqual(self.hook().stdout, "")
                self.assertFalse(self.marker.exists())

    def test_non_dict_tool_input_still_has_updated_input(self):
        self.write()
        out = self.hook({"session_id": "s1", "tool_name": "ExitPlanMode", "tool_input": "x"}).json()
        self.assertEqual(out["hookSpecificOutput"]["updatedInput"], {})

    def test_other_tool_and_opt_outs(self):
        self.write()
        self.assertEqual(self.hook({"session_id": "s1", "tool_name": "Bash", "tool_input": {}}).stdout, "")
        self.assertEqual(self.hook(env=self.herdr_env(HERDR_AGENTS_AUTO_ALLOW="off")).stdout, "")
        self.assertEqual(self.hook(env=self.herdr_env(HERDR_AGENTS="off")).stdout, "")
        self.assertTrue(self.marker.exists())
        self.assertTrue(self.hook().stdout)

    def test_garbage_fail_open(self):
        self.write()
        for raw in ("nope", "[]", ""):
            with self.subTest(raw):
                self.assertEqual(self.hook(raw=raw).stdout, "")
        self.assertTrue(self.marker.exists())

    def test_invalid_session_ids(self):
        for sid in ("../x", "", "a/b", None, 5):
            with self.subTest(sid):
                self.assertIsNone(plan_exit.marker_path(sid, env=self.env))
                self.assertEqual(self.hook({"session_id": sid, "tool_name": "ExitPlanMode",
                                            "tool_input": {}}).stdout, "")
        with self.assertRaises(Exception):
            plan_exit.write_marker("../x", "/p", env=self.env)

    def test_hooks_json_route(self):
        hooks = json.loads((REPO / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
        routes = {h["matcher"]: h["hooks"][0]["command"].rsplit(" ", 1)[-1] for h in hooks}
        self.assertEqual(routes["^ExitPlanMode$"], "pre-exit-plan")
        self.assertEqual(routes["^(Edit|Write|MultiEdit|NotebookEdit)$"], "pre-write")


if __name__ == "__main__":
    unittest.main()
