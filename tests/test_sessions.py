import json
import sys
import time
import unittest

from _base import LIB
from _t1base import T1TestCase

sys.path.insert(0, str(LIB))

from herdragent import sessions  # noqa: E402

PAST = time.time() - 48 * 3600


class SessionScopeTest(T1TestCase):
    def setUp(self):
        super().setUp()
        self.own = str(self.root / "own.sock")
        self.t1 = str(self.root / "t1.sock")
        self.fake_set(socket_path=self.own,
                      sessions=[{"default": True, "name": "default", "running": True, "socket_path": self.own},
                                {"default": False, "name": "t1", "running": True, "socket_path": self.t1}],
                      foreign_sessions={self.t1: {"running": True, "agents": []}})
        self.henv = self.herdr_env(CLAUDE_CODE_SESSION_ID="sess-root", HERDR_SOCKET_PATH=self.own)

    def put_meta(self, aid, sock=None, **fields):
        meta = {"id": aid, "role": "worker", "status": "working", "pane_id": f"x:p-{aid}", "tab_id": f"x:t-{aid}",
                "created_at": PAST, "updated_at": PAST, "session_id": f"s-{aid}", "created_tab": True}
        if sock is not None:
            meta["herdr_socket"] = sock
        meta.update(fields)
        d = self.agent_root / aid
        d.mkdir(parents=True, exist_ok=True)
        (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        return meta

    def foreign(self, running=True, agents=()):
        state = self.fake_read()
        state["foreign_sessions"] = {self.t1: {"running": running, "agents": list(agents)}}
        self.fake_write(state)

    def gc(self, *args):
        r = self.run_cli("gc", *args, env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_spawn_records_socket_and_root_session(self):
        aid = self.spawn("worker")
        meta = self.meta(aid)
        self.assertEqual(meta["herdr_socket"], self.own)
        self.assertEqual(meta["root_session_id"], "sess-root")

    def test_current_socket_falls_back_to_default_session(self):
        aid = self.spawn("worker", env=self.herdr_env(CLAUDE_CODE_SESSION_ID="sess-root"))
        self.assertEqual(self.meta(aid)["herdr_socket"], self.own)

    def test_gc_keeps_agents_of_a_running_foreign_session(self):
        self.foreign(agents=["claude-aaaaaa"])
        self.put_meta("claude-aaaaaa", self.t1)
        out = self.gc("--dry-run", "--close-idle")
        self.assertIn(f"keep claude-aaaaaa (herdr session {self.t1} is running)", out)
        self.assertNotIn("remove claude-aaaaaa", out)
        self.gc("--close-idle")
        self.assertTrue((self.agent_root / "claude-aaaaaa").exists())
        self.assertFalse([c for c in self.fake_read()["calls"] if c.get("socket") and c["mutating"]])

    def test_gc_removes_agents_of_a_stopped_session(self):
        self.foreign(running=False)
        self.put_meta("claude-bbbbbb", self.t1)
        self.assertIn("remove claude-bbbbbb", self.gc("--dry-run"))
        self.assertTrue((self.agent_root / "claude-bbbbbb").exists())
        self.gc()
        self.assertFalse((self.agent_root / "claude-bbbbbb").exists())

    def test_gc_stopped_session_still_honours_older_than(self):
        self.foreign(running=False)
        self.put_meta("claude-cccccc", self.t1, updated_at=time.time())
        self.assertNotIn("claude-cccccc", self.gc("--dry-run"))

    def test_gc_old_meta_alive_in_foreign_session_is_kept(self):
        self.foreign(agents=["claude-dddddd"])
        self.put_meta("claude-dddddd")
        out = self.gc("--dry-run")
        self.assertIn("keep claude-dddddd (alive in another herdr session)", out)
        self.gc()
        self.assertTrue((self.agent_root / "claude-dddddd").exists())

    def test_gc_old_meta_gone_everywhere_is_removed(self):
        self.put_meta("claude-eeeeee")
        self.assertIn("remove claude-eeeeee", self.gc("--dry-run"))
        self.gc()
        self.assertFalse((self.agent_root / "claude-eeeeee").exists())

    def test_gc_old_meta_kept_when_another_session_cannot_be_queried(self):
        t2 = str(self.root / "t2.sock")
        state = self.fake_read()
        state["sessions"].append({"default": False, "name": "t2", "running": True, "socket_path": t2})
        state["foreign_sessions"][t2] = {"running": True, "error": {"code": "cli_timeout", "message": "slow"}}
        self.fake_write(state)
        self.put_meta("claude-ffffff")
        self.assertIn("keep claude-ffffff (other herdr sessions not checked)", self.gc("--dry-run"))
        self.gc()
        self.assertTrue((self.agent_root / "claude-ffffff").exists())

    def test_gc_old_meta_ignores_listed_but_stopped_sessions(self):
        state = self.fake_read()
        state["sessions"].append({"default": False, "name": "t2", "running": True,
                                  "socket_path": str(self.root / "t2.sock")})
        self.fake_write(state)
        self.put_meta("claude-999999")
        self.assertIn("remove claude-999999", self.gc("--dry-run"))

    def test_list_is_scoped_and_all_shows_sessions(self):
        own = self.spawn("worker")
        self.foreign(agents=["claude-111111"])
        self.put_meta("claude-111111", self.t1)
        self.put_meta("claude-222222", str(self.root / "gone.sock"))
        self.put_meta("claude-333333")
        r = self.run_cli("list", "--json", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        ids = [row["id"] for row in json.loads(r.stdout)]
        self.assertEqual(ids, [own])
        r = self.run_cli("list", "--all", "--json", env=self.henv)
        rows = {row["id"]: row for row in json.loads(r.stdout)}
        self.assertEqual(set(rows), {own, "claude-111111", "claude-222222", "claude-333333"})
        self.assertEqual((rows["claude-111111"]["session"], rows["claude-111111"]["live"]), (self.t1, "idle"))
        self.assertEqual(rows["claude-222222"]["live"], "stopped")
        self.assertEqual(rows[own]["session"], self.own)
        self.assertEqual(rows["claude-333333"]["session"], "?")
        text = self.run_cli("list", "--all", env=self.henv).stdout
        self.assertIn(f"session={self.t1}", text)

    def test_list_all_survives_corrupt_meta(self):
        d = self.agent_root / "claude-bad000"
        d.mkdir(parents=True)
        (d / "meta.json").write_text("{half", encoding="utf-8")
        (self.agent_root / "claude-nometa").mkdir()
        r = self.run_cli("list", "--all", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("claude-bad000", r.stdout)
        self.assertIn("session=?", r.stdout)
        r = self.run_cli("list", "--all", "--json", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = {row["id"]: row for row in json.loads(r.stdout)}
        self.assertEqual((rows["claude-bad000"]["status"], rows["claude-bad000"]["session"]), ("corrupt", "?"))
        self.assertEqual(rows["claude-nometa"]["session"], "?")

    def test_orphan_sweep_ignores_foreign_sessions(self):
        self.foreign(agents=["claude-444444"])
        self.put_meta("claude-444444", self.t1, parent_agent_id="planner-gone00", pane_id="w1:p1", tab_id="w1:t1")
        out = self.gc("--orphans", "--dry-run")
        self.assertNotIn("claude-444444", out.replace("keep claude-444444", ""))
        self.gc("--orphans")
        self.assertIn("w1:p1", self.fake_panes())


class LiveStatusTest(unittest.TestCase):
    def test_pane_exists_error_is_unknown(self):
        from unittest import mock

        from herdragent import commands
        from herdragent.herdr import HerdrError

        with mock.patch.object(commands, "agent_info", return_value=None), \
                mock.patch.object(commands, "pane_exists", side_effect=HerdrError("cli_timeout", "slow")):
            self.assertEqual(commands.live_status({"id": "a", "pane_id": "w:p"}), "unknown")


class SessionHelpersTest(unittest.TestCase):
    def test_meta_socket_and_in_current(self):
        self.assertIsNone(sessions.meta_socket({}))
        self.assertIsNone(sessions.meta_socket({"herdr_socket": ""}))
        self.assertEqual(sessions.meta_socket({"herdr_socket": "/a/../b.sock"}), sessions.norm("/b.sock"))
        cur = sessions.norm("/b.sock")
        self.assertTrue(sessions.in_current({"herdr_socket": "/b.sock"}, cur))
        self.assertFalse(sessions.in_current({"herdr_socket": "/c.sock"}, cur))
        self.assertTrue(sessions.in_current({}, cur))
        self.assertTrue(sessions.in_current({"herdr_socket": "/c.sock"}, ""))

    def test_current_socket_from_env(self):
        self.assertEqual(sessions.current_socket({"HERDR_SOCKET_PATH": "/x/../y.sock"}), sessions.norm("/y.sock"))


if __name__ == "__main__":
    unittest.main()
