"""Contract: `herdr-agent list --json` gives the fields agent-worktree D13 `live_agents` (finish.py) consumes.

The consumer takes rows with `root_session_id == root_sid` and a realpath `cwd` under the task worktree,
treats `live` in {working, blocked, idle} as a hard blocker and the rest as warnings.
"""
import json
import os
import time
import unittest

from _t1base import T1TestCase

ROOT = "sess-root"
BLOCKING = {"working", "blocked", "idle"}
WARNING = {"done", "pane-only", "unknown", "stopped"}
LIVE_VALUES = BLOCKING | WARNING | {"gone", "?"}
OLD_FIELDS = {"id", "status", "live", "tab", "age_min"}
PAST = time.time() - 600


class ListContractTest(T1TestCase):
    def setUp(self):
        super().setUp()
        self.wt = self.root / "wt-real"
        (self.wt / "sub").mkdir(parents=True)
        self.link = self.root / "wt-link"
        os.symlink(self.wt, self.link)

    def put_agent(self, aid, status, cwd, root_sid, pane_status):
        meta = {"id": aid, "role": "worker", "status": status, "pane_id": f"w1:p-{aid}", "tab_id": f"w1:t-{aid}",
                "created_at": PAST, "updated_at": PAST, "session_id": f"s-{aid}", "created_tab": True,
                "cwd": str(cwd), "root_session_id": root_sid}
        d = self.agent_root / aid
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        self.fake_add_pane(meta["pane_id"], meta["tab_id"], agent_name=aid, agent="claude", agent_status=pane_status)

    def rows(self, *extra):
        r = self.run_cli("list", "--json", *extra, env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        return {row["id"]: row for row in json.loads(r.stdout)}

    def seed(self):
        self.put_agent("claude-work01", "working", self.link / "sub", ROOT, "working")
        self.put_agent("claude-done01", "done", self.link / "sub", ROOT, "done")
        self.put_agent("claude-other1", "working", self.link / "sub", "sess-other", "working")
        bad = self.agent_root / "claude-bad000"
        bad.mkdir()
        (bad / "meta.json").write_text("{half", encoding="utf-8")

    def test_every_row_has_consumer_fields(self):
        self.seed()
        rows = self.rows()
        self.assertEqual(set(rows), {"claude-work01", "claude-done01", "claude-other1", "claude-bad000"})
        for row in rows.values():
            for field in ("id", "live", "cwd", "root_session_id"):
                self.assertIn(field, row)
            self.assertIn(row["live"], LIVE_VALUES)

    def test_cwd_is_realpath_and_root_session_is_carried(self):
        self.seed()
        rows = self.rows()
        real_sub = os.path.realpath(self.link / "sub")
        self.assertEqual(real_sub, str(self.wt / "sub"))
        self.assertNotEqual(real_sub, str(self.link / "sub"))
        for aid in ("claude-work01", "claude-done01"):
            self.assertEqual(rows[aid]["cwd"], real_sub)
            self.assertEqual(rows[aid]["root_session_id"], ROOT)
        self.assertEqual(rows["claude-other1"]["root_session_id"], "sess-other")

    def test_live_values_match_consumer_sets(self):
        self.seed()
        rows = self.rows()
        self.assertIn(rows["claude-work01"]["live"], BLOCKING)
        self.assertIn(rows["claude-done01"]["live"], WARNING)
        self.assertEqual(rows["claude-work01"]["live"], "working")
        self.assertEqual(rows["claude-done01"]["live"], "done")

    def test_consumer_selection_finds_only_own_root_under_worktree(self):
        self.seed()
        wt = os.path.realpath(self.link)
        picked = sorted(
            row["id"] for row in self.rows().values()
            if row["root_session_id"] == ROOT and row["cwd"] and
            (row["cwd"] == wt or row["cwd"].startswith(wt + os.sep)))
        self.assertEqual(picked, ["claude-done01", "claude-work01"])

    def test_corrupt_row_is_null_safe(self):
        self.seed()
        row = self.rows()["claude-bad000"]
        self.assertEqual((row["status"], row["live"], row["cwd"], row["root_session_id"]),
                         ("corrupt", "?", None, None))

    def test_missing_cwd_and_empty_root_session_are_null(self):
        self.put_agent("claude-bare01", "working", "", "", "working")
        meta_path = self.agent_root / "claude-bare01" / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        del meta["cwd"]
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        row = self.rows()["claude-bare01"]
        self.assertIsNone(row["cwd"])
        self.assertIsNone(row["root_session_id"])

    def test_old_fields_unchanged(self):
        self.seed()
        row = self.rows()["claude-work01"]
        self.assertTrue(OLD_FIELDS <= set(row))
        self.assertEqual((row["status"], row["tab"]), ("working", "w1:t-claude-work01"))
        self.assertGreaterEqual(row["age_min"], 9.9)
        self.assertEqual(set(row), OLD_FIELDS | {"cwd", "root_session_id"})

    def test_all_adds_only_session(self):
        self.seed()
        rows = self.rows("--all")
        self.assertEqual(set(rows["claude-work01"]), OLD_FIELDS | {"cwd", "root_session_id", "session"})
        self.assertEqual(rows["claude-bad000"]["session"], "?")


if __name__ == "__main__":
    unittest.main()
