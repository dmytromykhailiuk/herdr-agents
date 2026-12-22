import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import LIB  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent import autonomy, policy, worktree  # noqa: E402

SID = "root-sid-1"
ASKERS = {
    "auto": {"triage", "research", "reproducer", "planner", "design", "verify", "review", "main"},
    "full-auto": {"triage", "research", "reproducer", "planner", "review", "main"},
}


def write_state(state_dir, sid=SID, raw=None, **fields):
    path = Path(state_dir) / "sessions" / f"{sid}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if raw is None:
        data = {"version": 1, "root_session_id": sid, "status": "active", "mode": "single",
                "anchor": "/repo", "task": {"slug": "t"},
                "repos": [{"main_root": "/repo", "worktree": "/repo/.worktrees/t"}]}
        data.update(fields)
        raw = json.dumps({k: v for k, v in data.items() if v is not None})
    path.write_text(raw, encoding="utf-8")


class StateCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(os.path.realpath(tempfile.mkdtemp(prefix="herdr-autonomy-")))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.state_dir = self.root / "wt-state"
        self.env = {"AGENT_WORKTREE_STATE_DIR": str(self.state_dir), "HOME": str(self.root / "home")}


class TaskAutonomyTest(StateCase):
    def mode(self, sid=SID, env=None):
        return worktree.task_autonomy(sid, env if env is not None else self.env)

    def test_valid_modes(self):
        for m in autonomy.MODES:
            with self.subTest(m):
                write_state(self.state_dir, autonomy=m)
                self.assertEqual(self.mode(), m)

    def test_lazy_task_without_repos_is_active(self):
        write_state(self.state_dir, mode="lazy", repos=[], autonomy="full-auto")
        self.assertEqual(self.mode(), "full-auto")

    def test_degrades_to_interactive(self):
        cases = {
            "old state without field": dict(autonomy=None),
            "unknown value": dict(autonomy="turbo"),
            "non-string value": dict(autonomy=["auto"]),
            "finished": dict(status="finished", autonomy="auto"),
            "repos not a list": dict(repos=None, autonomy="auto"),
        }
        for name, fields in cases.items():
            with self.subTest(name):
                write_state(self.state_dir, **fields)
                self.assertEqual(self.mode(), "interactive")

    def test_missing_broken_and_foreign(self):
        self.assertEqual(self.mode(), "interactive")
        write_state(self.state_dir, raw="{not json")
        self.assertEqual(self.mode(), "interactive")
        write_state(self.state_dir, raw="[1, 2]")
        self.assertEqual(self.mode(), "interactive")
        write_state(self.state_dir, autonomy="auto")
        self.assertEqual(self.mode("other-sid"), "interactive")
        for sid in (None, "", "../x", "a/b"):
            with self.subTest(sid=sid):
                self.assertEqual(self.mode(sid), "interactive")

    def test_xdg_state_home_fallback(self):
        xdg = self.root / "xdg"
        write_state(xdg / "agent-worktree", autonomy="auto")
        self.assertEqual(self.mode(env={"XDG_STATE_HOME": str(xdg), "HOME": str(self.root / "home")}), "auto")


class RootSessionTest(StateCase):
    def test_order(self):
        env = {"HERDR_ROOT_SESSION_ID": "root", "CLAUDE_CODE_SESSION_ID": "own"}
        self.assertEqual(autonomy.root_session({"session_id": "payload"}, env), "root")
        self.assertEqual(autonomy.root_session({"session_id": "payload"}, {"CLAUDE_CODE_SESSION_ID": "own"}),
                         "payload")
        self.assertEqual(autonomy.root_session({}, {"CLAUDE_CODE_SESSION_ID": "own"}), "own")
        self.assertEqual(autonomy.root_session(None, {"CLAUDE_CODE_SESSION_ID": "own"}), "own")
        self.assertIsNone(autonomy.root_session({}, {}))

    def test_current_reads_root_state(self):
        write_state(self.state_dir, autonomy="auto")
        child = dict(self.env, HERDR_ROOT_SESSION_ID=SID)
        self.assertEqual(autonomy.current({"session_id": "child-own"}, child), "auto")
        self.assertEqual(autonomy.current({"session_id": SID}, self.env), "auto")
        self.assertEqual(autonomy.current({}, dict(self.env, CLAUDE_CODE_SESSION_ID=SID)), "auto")
        self.assertEqual(autonomy.current({"session_id": "child-own"}, self.env), "interactive")


class MayAskTest(unittest.TestCase):
    def test_interactive_allows_everyone(self):
        for kind in policy.ALL_KINDS + ("", "main"):
            for mode in ("interactive", None, "turbo"):
                with self.subTest(kind=kind, mode=mode):
                    self.assertTrue(autonomy.may_ask(kind, mode))

    def test_table(self):
        for mode, askers in ASKERS.items():
            for kind in policy.ALL_KINDS + ("main",):
                with self.subTest(mode=mode, kind=kind):
                    self.assertEqual(autonomy.may_ask(kind, mode), kind in askers)

    def test_forbidden_in_both_modes(self):
        for kind in ("implementer", "critic", "test-strategy", "test-review"):
            for mode in ("auto", "full-auto"):
                with self.subTest(kind=kind, mode=mode):
                    self.assertFalse(autonomy.may_ask(kind, mode))

    def test_design_and_verify_only_in_auto(self):
        for kind in ("design", "verify"):
            self.assertTrue(autonomy.may_ask(kind, "auto"))
            self.assertFalse(autonomy.may_ask(kind, "full-auto"))

    def test_review_and_main_always(self):
        for kind in ("review", "", None, "main"):
            for mode in ("auto", "full-auto"):
                with self.subTest(kind=kind, mode=mode):
                    self.assertTrue(autonomy.may_ask(kind, mode))


class KindRulesTest(unittest.TestCase):
    def test_interactive_and_leaf_kinds_empty(self):
        for kind in policy.ORCHESTRATOR_KINDS + ("",):
            self.assertEqual(autonomy.kind_rules(kind, "interactive"), "")
            self.assertEqual(autonomy.kind_rules(kind, "turbo"), "")
        for kind in policy.LEAF_KINDS + (policy.LEGACY,):
            self.assertEqual(autonomy.kind_rules(kind, "auto"), "")

    def test_first_line_and_ask_rule_match_table(self):
        for mode in ("auto", "full-auto"):
            for kind in policy.ORCHESTRATOR_KINDS + ("",):
                with self.subTest(mode=mode, kind=kind):
                    text = autonomy.kind_rules(kind, mode)
                    self.assertEqual(text.splitlines()[0], f"Task autonomy ({mode})")
                    self.assertEqual("Never call AskUserQuestion" in text, not autonomy.may_ask(kind, mode))
                    self.assertIn("Never stop idle", text)

    def test_exit3_default_iff_kind_may_not_ask(self):
        for mode in ("auto", "full-auto"):
            for kind in policy.ORCHESTRATOR_KINDS:
                with self.subTest(mode=mode, kind=kind):
                    text = autonomy.kind_rules(kind, mode)
                    self.assertEqual("Exit 3 from a child" in text, not autonomy.may_ask(kind, mode))
                    if not autonomy.may_ask(kind, mode):
                        for needle in ("do not ask", "which tab waits for the user",
                                       "Needs you list of your result file", "run `wait <id>` again"):
                            self.assertIn(needle, text)
                        self.assertEqual(text.count("Exit 3 from a child"), 1)
        for kind in ("critic", "test-strategy", "test-review", "implementer"):
            for mode in ("auto", "full-auto"):
                self.assertIn("Exit 3 from a child", autonomy.kind_rules(kind, mode))
        for kind in ("design", "verify"):
            self.assertNotIn("Exit 3 from a child", autonomy.kind_rules(kind, "auto"))
            self.assertIn("Exit 3 from a child", autonomy.kind_rules(kind, "full-auto"))
        for mode in ("auto", "full-auto"):
            main = autonomy.kind_rules("", mode)
            self.assertEqual(main.count("Exit 3 from a child"), 1)
            self.assertIn("Needs you list of your report", main)

    def test_planner(self):
        auto = autonomy.kind_rules("planner", "auto")
        full = autonomy.kind_rules("planner", "full-auto")
        self.assertIn("The user still approves the plan", auto)
        self.assertNotIn("Approved by: planner (full-auto)", auto)
        for needle in ("Approved by: planner (full-auto)", "Critic is mandatory", "`done --status approved`",
                       "## Open questions"):
            self.assertIn(needle, full)
        for text in (auto, full):
            self.assertIn("only when the task itself is unclear", text)
            self.assertIn("Design and Test Strategy", text)

    def test_design(self):
        self.assertIn("The user approves the mockups", autonomy.kind_rules("design", "auto"))
        self.assertIn("Approve the mockups yourself", autonomy.kind_rules("design", "full-auto"))

    def test_verify(self):
        auto = autonomy.kind_rules("verify", "auto")
        full = autonomy.kind_rules("verify", "full-auto")
        for text in (auto, full):
            self.assertIn("without `--max-failed`", text)
            self.assertIn("Browser QA consent is given automatically", text)
            self.assertIn("not part of this change", text)
        self.assertIn("Ask the user only to escalate", auto)
        self.assertIn('vloop decide accept --run <id> --note "full-auto: attempt cap reached, change unverified"',
                      full)
        self.assertIn("UNVERIFIED", full)

    def test_implementer_and_others(self):
        impl = autonomy.kind_rules("implementer", "auto")
        for needle in ("3 test-review rounds", "`needs_plan`", "agent-report note assumption", "not_reproduced",
                       "Exit 3", "Decide about Test Review and Verify", "both run by default, and any doubt means run"):
            self.assertIn(needle, impl)
        self.assertIn("`cannot_reproduce` without asking", autonomy.kind_rules("reproducer", "auto"))
        self.assertIn("propose a setup task", autonomy.kind_rules("test-strategy", "full-auto"))
        for kind in ("critic", "test-review"):
            self.assertIn("simplest compatible reading", autonomy.kind_rules(kind, "auto"))
        self.assertIn("Unchanged", autonomy.kind_rules("review", "full-auto"))

    def test_main(self):
        auto = autonomy.kind_rules("", "auto")
        full = autonomy.kind_rules("", "full-auto")
        for text in (auto, full):
            for needle in ("Triage → Planner → Implementer → Verify", "Needs you", "agent-worktree autonomy --log",
                           "finish-task", "Exit 3",
                           "Implementer `done_no_verify`: do not start Verify, unless an earlier Implementer run that ended "
                           "with another status has no Verify result `passed` or `declined` yet."):
                self.assertIn(needle, text)
        self.assertIn("The user approves the plan", auto)
        self.assertIn("The Planner approves the plan itself", full)
        self.assertIn('vloop skip --reason "full-auto: stale verify owner"', full)
        self.assertEqual(autonomy.kind_rules("main", "auto"), auto)


if __name__ == "__main__":
    unittest.main()
