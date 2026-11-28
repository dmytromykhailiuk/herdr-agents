import json
import shutil
import unittest

from _t1base import T1TestCase


class CascadeTest(T1TestCase):
    def tree(self):
        planner = self.spawn("planner", "--kind", "planner")
        research = self.spawn("research", "--kind", "research", env=self.agent_env(planner))
        explore = self.spawn("explore", "--kind", "readonly", env=self.agent_env(research))
        return planner, research, explore

    def tabs(self, *aids):
        return [self.meta(a)["tab_id"] for a in aids]

    def test_dead_closes_descendants(self):
        planner, research, explore = self.tree()
        child_tabs = self.tabs(research, explore)
        self.kill_tab(planner)
        r = self.run_cli("wait", planner, env=self.henv)
        self.assertEqual(r.returncode, 5, r.stderr)
        for tab in child_tabs:
            self.assertFalse(self.tab_exists(tab))
        closes = [c[2] for c in self.fake_calls() if c[:2] == ["tab", "close"]]
        self.assertEqual(closes, list(reversed(child_tabs)))
        self.assertEqual(self.meta(explore)["closed_by"], f"cascade:{planner}")

    def test_close_closes_descendants(self):
        planner, research, explore = self.tree()
        tabs = self.tabs(planner, research, explore)
        r = self.run_cli("close", planner, "--force", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        for tab in tabs:
            self.assertFalse(self.tab_exists(tab))

    def test_done_closes_descendants_before_itself(self):
        planner, research, explore = self.tree()
        tabs = self.tabs(planner, research, explore)
        plan = self.write_file("r.md")
        self.assertEqual(self.done(planner, "rejected", plan).returncode, 0)
        r = self.run_cli("wait", planner, "--close", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        closes = [c[2] for c in self.fake_calls() if c[:2] == ["tab", "close"]]
        self.assertEqual(closes, [tabs[2], tabs[1], tabs[0]])
        self.assertEqual(json.loads(r.stdout)["status"], "rejected")

    def test_keep_does_not_cascade(self):
        planner, research, _ = self.tree()
        self.assertEqual(self.done(planner, "rejected", self.write_file("r.md")).returncode, 0)
        r = self.run_cli("wait", planner, env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.tab_exists(self.meta(research)["tab_id"]))


class OrphanGcTest(T1TestCase):
    def test_orphans_dry_run_then_close(self):
        planner = self.spawn("planner", "--kind", "planner")
        child = self.spawn("explore", "--kind", "readonly", env=self.agent_env(planner))
        worker = self.spawn("worker")
        child_tab = self.meta(child)["tab_id"]
        self.kill_tab(planner)
        r = self.run_cli("gc", "--orphans", "--dry-run", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"close {child} (orphan", r.stdout)
        self.assertNotIn(worker, r.stdout)
        self.assertTrue(self.tab_exists(child_tab))
        r = self.run_cli("gc", "--orphans", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.tab_exists(child_tab))
        self.assertTrue(self.tab_exists(self.meta(worker)["tab_id"]))

    def test_missing_parent_meta_is_orphan(self):
        planner = self.spawn("planner", "--kind", "planner")
        child = self.spawn("explore", "--kind", "readonly", env=self.agent_env(planner))
        shutil.rmtree(self.agent_root / planner)
        r = self.run_cli("gc", "--orphans", env=self.henv)
        self.assertIn(child, r.stdout)
        self.assertFalse(self.tab_exists(self.meta(child)["tab_id"]))

    def test_orchestrator_spawn_sweeps_orphans(self):
        planner = self.spawn("planner", "--kind", "planner")
        child = self.spawn("explore", "--kind", "readonly", env=self.agent_env(planner))
        self.kill_tab(planner)
        self.spawn("research", "--kind", "research")
        self.assertFalse(self.tab_exists(self.meta(child)["tab_id"]))


class ArtifactsGcTest(T1TestCase):
    def test_removes_old_session_dirs_except_current(self):
        import os
        import time
        base = self.root / ".agent-session"
        old, cur, new = base / "sess-old", base / "sess-root", base / "sess-new"
        for d in (old, cur, new):
            (d / "t").mkdir(parents=True)
            (d / "t" / "f.md").write_text("x", encoding="utf-8")
        past = time.time() - 48 * 3600
        for d in (old, cur):
            for p in (d, d / "t", d / "t" / "f.md"):
                os.utime(p, (past, past))
        r = self.run_cli("gc", "--artifacts", "--dry-run", env=self.henv)
        self.assertIn(str(old), r.stdout)
        self.assertTrue(old.exists())
        r = self.run_cli("gc", "--artifacts", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(old.exists())
        self.assertTrue(cur.exists())
        self.assertTrue(new.exists())


if __name__ == "__main__":
    unittest.main()
