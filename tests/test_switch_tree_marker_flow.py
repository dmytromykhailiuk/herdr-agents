import json
import subprocess
import unittest

from test_switch_profile import FAST, ROOT_SID, SwitchCase, iso_ago

REFUSAL = "a profile switch of this session tree is in progress"


class TreeMarkerFlowTest(SwitchCase):
    def env_for(self, config_dir):
        env = self.herdr_env(CLAUDE_CODE_SESSION_ID=ROOT_SID, **FAST)
        if config_dir is None:
            env.pop("CLAUDE_CONFIG_DIR", None)
        else:
            env["CLAUDE_CONFIG_DIR"] = str(config_dir)
        return env

    def agent_names(self):
        if not self.agent_root.exists():
            return set()
        return {d.name for d in self.agent_root.iterdir()}

    def tab_creates(self):
        return [c for c in self.calls() if c["argv"][:2] == ["tab", "create"]]

    def hold(self, config_dir, *extra, pid=None):
        pid = pid or self.sleeper().pid
        r = self.switch(config_dir, "--hold-pid", str(pid), *extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return pid

    def spawn_cli(self, env, *args):
        return self.run_cli("spawn", "explore", "--kind", "readonly", *args, "--prompt", "hello", env=env)

    def assert_refused(self, env):
        agents, creates = self.agent_names(), len(self.tab_creates())
        r = self.spawn_cli(env)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn(REFUSAL, r.stderr)
        self.assertEqual(self.agent_names(), agents)
        self.assertEqual(len(self.tab_creates()), creates)

    def assert_spawns(self, env):
        agents = self.agent_names()
        r = self.spawn_cli(env)
        self.assertEqual(r.returncode, 0, r.stderr)
        new = self.agent_names() - agents
        self.assertEqual(new, {r.stdout.strip()})
        return r.stdout.strip()

    def start_switch(self, *extra):
        proc = self.popen_cli("switch-profile", "--root", ROOT_SID, "--config-dir", str(self.personal),
                              "--target-name", "personal", "--json", *extra, env=self.henv)

        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.communicate()
        self.addCleanup(stop)
        return proc

    def write_marker(self, doc):
        path = self.tree_marker()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")

    def live_marker_doc(self, **override):
        pid = self.sleeper().pid
        start = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True)
        doc = {"root_session_id": ROOT_SID, "target_config_dir": str(self.personal), "started_at": iso_ago(0),
               "by_pid": pid, "by_pid_start": " ".join(start.stdout.split())}
        doc.update(override)
        return doc

    def test_hold_pid_marker_refuses_old_profile_and_lets_target_through(self):
        orch = self.spawn("planner", "--kind", "planner")
        orch_env = self.agent_env(orch)
        pid = self.hold(self.personal)
        doc = json.loads(self.tree_marker().read_text(encoding="utf-8"))
        self.assertEqual(doc["by_pid"], pid)
        self.assertEqual(doc["root_session_id"], ROOT_SID)
        self.assertEqual(doc["target_config_dir"], str(self.personal))

        self.assert_refused(self.henv)
        self.assert_refused(orch_env)
        self.assert_spawns(self.env_for(self.personal))

    def test_release_removes_marker_and_old_profile_spawns_again(self):
        self.hold(self.personal)
        self.assert_refused(self.henv)
        r = self.switch("", "--release")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.tree_marker().exists())
        self.assert_spawns(self.henv)

    def test_release_needs_no_config_dir(self):
        self.hold(self.personal)
        r = self.run_cli("switch-profile", "--root", ROOT_SID, "--release", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.tree_marker().exists())

    def test_dead_holder_without_release_unblocks_spawn(self):
        holder = self.sleeper()
        self.hold(self.personal, pid=holder.pid)
        self.assert_refused(self.henv)
        holder.kill()
        holder.wait()
        self.assert_spawns(self.henv)

    def test_default_profile_target(self):
        self.hold("")
        doc = json.loads(self.tree_marker().read_text(encoding="utf-8"))
        self.assertEqual(doc["target_config_dir"], "")
        self.assert_spawns(self.env_for(None))
        self.assert_refused(self.env_for(self.work))

    def test_marker_lives_only_while_a_running_switch_does(self):
        orch = self.spawn("planner", "--kind", "planner")
        orch_env = self.agent_env(orch)
        child = self.spawn("explore", "--kind", "readonly", env=orch_env)
        self.set_status(child, "working")
        proc = self.start_switch("--working-timeout", "3")
        self.wait_for_path(self.tree_marker())
        self.assertIsNone(proc.poll())
        self.assertEqual(json.loads(self.tree_marker().read_text(encoding="utf-8"))["by_pid"], proc.pid)

        self.assert_refused(orch_env)
        self.assertIsNone(proc.poll(), "the switch ended before the refusal was checked")

        out, err = proc.communicate(timeout=120)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual({e["id"] for e in json.loads(out)["switched"]}, {child, orch})
        self.assertFalse(self.tree_marker().exists())
        self.assert_spawns(self.henv)

    def test_corrupt_marker_does_not_block_spawn(self):
        for text in ("{not json", "", "[]", json.dumps({"root_session_id": ROOT_SID})):
            with self.subTest(text=text):
                self.write_marker(text)
                self.assert_spawns(self.henv)

    def test_marker_of_another_root_does_not_block_spawn(self):
        self.write_marker(self.live_marker_doc())
        self.assert_refused(self.henv)
        self.write_marker(self.live_marker_doc(root_session_id="some-other-root"))
        self.assert_spawns(self.henv)

    def test_stale_or_reused_pid_marker_does_not_block_spawn(self):
        self.write_marker(self.live_marker_doc(by_pid_start="Thu Jan  1 00:00:00 1970"))
        self.assert_spawns(self.henv)
        self.write_marker(self.live_marker_doc(started_at=iso_ago(11000)))
        self.assert_spawns(self.henv)

    def test_check_mode_writes_no_marker(self):
        r = self.switch(str(self.personal), "--check")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.tree_marker().exists())
        self.assert_spawns(self.henv)


if __name__ == "__main__":
    unittest.main()
