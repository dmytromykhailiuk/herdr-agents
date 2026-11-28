import unittest

from _t1base import T1TestCase


class FocusOnSpawnTest(T1TestCase):
    def create_call(self):
        return [c for c in self.fake_calls() if c[:2] == ["tab", "create"]][-1]

    def test_interactive_auto_follows_parent_focus(self):
        for focused, flag in (("w1:t1", "--focus"), (None, "--no-focus")):
            with self.subTest(focused=focused):
                self.fake_set(focused_tab=focused)
                self.spawn("research", "--kind", "research")
                self.assertIn(flag, self.create_call())

    def test_non_interactive_default_never(self):
        self.fake_set(focused_tab="w1:t1")
        aid = self.spawn("worker")
        self.assertIn("--no-focus", self.create_call())
        self.assertEqual(self.meta(aid)["focus"], "never")

    def test_explicit_modes(self):
        self.fake_set(focused_tab=None)
        self.spawn("worker", "--focus")
        self.assertIn("--focus", self.create_call())
        self.spawn("worker", "--focus", "always")
        self.assertIn("--focus", self.create_call())
        self.fake_set(focused_tab="w1:t1")
        self.spawn("research", "--kind", "research", "--focus", "never")
        self.assertIn("--no-focus", self.create_call())
        self.spawn("worker", "--focus", "auto")
        self.assertIn("--focus", self.create_call())

    def test_parent_tab_resolved_from_pane(self):
        self.fake_add_pane("w1:p9", "w1:t9")
        self.fake_set(focused_tab="w1:t9")
        aid = self.spawn("research", "--kind", "research", env=dict(self.henv, HERDR_PANE_ID="w1:p9"))
        self.assertEqual(self.meta(aid)["parent_tab_id"], "w1:t9")
        self.assertIn("--focus", self.create_call())


class FocusReturnTest(T1TestCase):
    def finish(self, aid):
        report = self.write_file("r.md")
        self.assertEqual(self.done(aid, "done", report).returncode, 0)
        r = self.run_cli("wait", aid, "--close", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)

    def focus_calls(self):
        return [c for c in self.fake_calls() if c[:2] == ["tab", "focus"]]

    def test_focus_returns_to_parent_when_agent_tab_focused(self):
        self.fake_set(focused_tab="w1:t1")
        aid = self.spawn("research", "--kind", "research")
        self.assertEqual(self.fake_read()["focused_tab"], self.meta(aid)["tab_id"])
        self.finish(aid)
        self.assertEqual(self.focus_calls(), [["tab", "focus", "w1:t1"]])
        self.assertEqual(self.fake_read()["focused_tab"], "w1:t1")

    def test_no_focus_change_when_agent_tab_not_focused(self):
        aid = self.spawn("research", "--kind", "research")
        self.fake_set(focused_tab="w1:t1")
        self.finish(aid)
        self.assertEqual(self.focus_calls(), [])

    def test_parent_pane_moved(self):
        self.fake_set(focused_tab="w1:t1")
        aid = self.spawn("research", "--kind", "research")
        with self.fake_locked() as state:
            state["panes"]["w1:p1"]["tab_id"] = "w1:t5"
            state["tabs"]["w1:t5"] = {"tab_id": "w1:t5", "workspace_id": "w1", "label": "moved", "number": 9}
        self.finish(aid)
        self.assertEqual(self.focus_calls(), [["tab", "focus", "w1:t5"]])

    def test_non_interactive_close_keeps_old_behaviour(self):
        self.fake_set(focused_tab=None)
        r = self.run_cli("run", "worker", "--focus", "--prompt", "x", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.focus_calls(), [])


class NotificationTest(T1TestCase):
    def notifications(self):
        return self.fake_read().get("notifications", [])

    def test_blocked_notifies_when_tab_not_focused(self):
        aid = self.spawn("planner", "--kind", "planner")
        self.set_status(aid, "blocked")
        r = self.run_cli("wait", aid, "--timeout", "4", env=self.henv)
        self.assertEqual(r.returncode, 4, r.stderr)
        notes = self.notifications()
        self.assertEqual(len(notes), 1)
        self.assertIn(aid, notes[0]["title"])
        self.assertIn("planner", notes[0]["body"])
        self.assertEqual(notes[0]["sound"], "request")

    def test_idle_without_done_notifies(self):
        aid = self.spawn("research", "--kind", "research")
        r = self.run_cli("wait", aid, "--timeout", "4", env=self.henv)
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertEqual(len(self.notifications()), 1)

    def test_focused_tab_gets_no_notification(self):
        aid = self.spawn("research", "--kind", "research")
        self.fake_set(focused_tab=self.meta(aid)["tab_id"])
        self.set_status(aid, "blocked")
        self.assertEqual(self.run_cli("wait", aid, "--timeout", "4", env=self.henv).returncode, 4)
        self.assertEqual(self.notifications(), [])

    def test_shown_false_does_not_fail_wait(self):
        self.fake_set(notification_client=False)
        aid = self.spawn("research", "--kind", "research")
        report = self.write_file("r.md")
        r = self.run_cli("wait", aid, "--timeout", "4", env=self.henv)
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertEqual(self.done(aid, "done", report).returncode, 0)
        self.assertEqual(self.run_cli("wait", aid, "--close", env=self.henv).returncode, 0)


if __name__ == "__main__":
    unittest.main()
