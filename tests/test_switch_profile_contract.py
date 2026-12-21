import json
import os
import sys
import unittest

from test_switch_profile import FAST, ROOT_SID, SwitchCase

RESULT_KEYS = ("switched", "skipped", "failed", "untrusted", "live")


def consumer_argv(config_dir, target, check):
    argv = ["switch-profile", "--root", ROOT_SID, "--config-dir", config_dir]
    if target:
        argv += ["--target-name", target]
    if check:
        argv.append("--check")
    argv.append("--json")
    return argv


class SwitchProfileContractTest(SwitchCase):
    def call(self, config_dir, target, check=False):
        return self.run_cli(*consumer_argv(config_dir, target, check), env=self.henv, timeout=120)

    def assert_schema(self, doc):
        for key in RESULT_KEYS:
            self.assertIsInstance(doc.get(key), list, key)

    def test_no_agents_has_all_list_keys(self):
        for check in (True, False):
            with self.subTest(check=check):
                r = self.call("", "personal", check)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.json(), {"switched": [], "skipped": [], "failed": [], "untrusted": [], "live": []})

    def test_live_agent_entry_has_id_and_session_id(self):
        aid = self.spawn("worker")
        meta = self.meta(aid)
        r = self.call("", "personal")
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = r.json()
        self.assert_schema(doc)
        self.assertEqual(len(doc["switched"]), 1)
        entry = doc["switched"][0]
        self.assertEqual(entry["id"], aid)
        self.assertEqual(entry["session_id"], meta["session_id"])
        self.assertIsInstance(entry["id"], str)
        self.assertEqual(doc["live"], [aid])

    def test_check_lists_same_agent_without_changes(self):
        aid = self.spawn("worker")
        before = self.meta(aid)
        n_mut = len(self.fake_calls(mutating=True))
        r = self.call("", "personal", check=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = r.json()
        self.assert_schema(doc)
        self.assertEqual([e["id"] for e in doc["switched"]], [aid])
        self.assertEqual(doc["switched"][0]["session_id"], before["session_id"])
        self.assertEqual(len(self.fake_calls(mutating=True)), n_mut)
        self.assertEqual(self.meta(aid), before)
        self.assertFalse((self.agent_root / aid / "switching.json").exists())

    def test_named_profile_argv(self):
        aid = self.spawn("worker")
        r = self.run_cli("switch-profile", "--root", ROOT_SID, "--config-dir", str(self.personal),
                         "--target-name", "work", "--json", env=self.henv, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = r.json()
        self.assert_schema(doc)
        self.assertEqual([e["id"] for e in doc["switched"]], [aid])
        self.assertEqual(self.launch_record(aid)["env"]["CLAUDE_CONFIG_DIR"], str(self.personal))

    def test_untrusted_cwd_exits_8_and_lists_cwd(self):
        aid = self.spawn("worker")
        (self.home / ".claude.json").write_text(json.dumps({"projects": {}}), encoding="utf-8")
        before_rec = self.launch_record(aid)
        for check in (True, False):
            with self.subTest(check=check):
                r = self.call("", "personal", check)
                self.assertEqual(r.returncode, 8, r.stderr)
                doc = r.json()
                self.assert_schema(doc)
                self.assertIn(str(self.root), doc["untrusted"])
                self.assertEqual(doc["switched"], [])
        self.assertEqual(self.launch_record(aid), before_rec)
        self.assertFalse((self.agent_root / aid / "switching.json").exists())

    def mcp_folder(self, name, settings=True):
        path = self.root / "parent" / name
        (path / ".claude").mkdir(parents=True)
        if settings:
            (path / ".claude" / "settings.local.json").write_text(json.dumps({"enableAllProjectMcpServers": True}),
                                                                  encoding="utf-8")
        else:
            (path / ".mcp.json").write_text("{}", encoding="utf-8")
        return path

    def spawn_in(self, name, cwd):
        r = self.run_cli("spawn", name, "--cwd", str(cwd), "--prompt", "hello", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def write_target(self, *trusted):
        config = self.personal / ".claude.json"
        data = {"numStartups": 7, "projects": {str(p): {"hasTrustDialogAccepted": True, "allowedTools": ["x"]}
                                               for p in trusted}}
        config.write_text(json.dumps(data), encoding="utf-8")
        return config, data

    def assert_inherits(self, folder):
        aid = self.spawn_in("worker", folder)
        config, data = self.write_target(self.root / "parent")
        before = config.read_bytes()
        backup = self.personal / ".claude.json.herdr-agent.bak"
        r = self.call(str(self.personal), "personal", check=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = r.json()
        self.assertEqual((doc["untrusted"], [e["id"] for e in doc["switched"]]), ([], [aid]))
        self.assertEqual(config.read_bytes(), before)
        self.assertFalse(backup.exists())
        r = self.call(str(self.personal), "personal")
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = r.json()
        self.assertEqual(sorted(doc), sorted(RESULT_KEYS))
        self.assertEqual((doc["untrusted"], [e["id"] for e in doc["switched"]]), ([], [aid]))
        data["projects"][str(folder)] = {"hasTrustDialogAccepted": True}
        self.assertEqual(json.loads(config.read_text(encoding="utf-8")), data)
        self.assertIn(f"auto-trusted {folder} (parent {self.root / 'parent'} is trusted)", r.stderr)
        self.assertEqual(self.launch_record(aid)["env"]["CLAUDE_CONFIG_DIR"], str(self.personal))

    def test_mcp_preapproval_folder_inherits_parent_trust(self):
        self.assert_inherits(self.mcp_folder("repo"))

    def test_mcp_json_folder_inherits_parent_trust(self):
        self.assert_inherits(self.mcp_folder("repo", settings=False))

    def test_folder_without_trusted_ancestor_blocks_every_grant(self):
        inheritable = self.mcp_folder("repo")
        lone = self.root / "lone"
        lone.mkdir()
        self.spawn_in("inheritable", inheritable)
        self.spawn_in("lone", lone)
        config, _data = self.write_target(self.root / "parent")
        before = config.read_bytes()
        for check in (True, False):
            with self.subTest(check=check):
                r = self.call(str(self.personal), "personal", check)
                self.assertEqual(r.returncode, 8, r.stderr)
                self.assertEqual(r.json()["untrusted"], [str(lone)])
                self.assertEqual(config.read_bytes(), before)
                self.assertFalse(self.tree_marker().exists())

    def test_failed_trust_write_refuses(self):
        folder = self.mcp_folder("repo")
        aid = self.spawn_in("worker", folder)
        config, _data = self.write_target(self.root / "parent")
        before, before_rec, before_meta = config.read_bytes(), self.launch_record(aid), self.meta(aid)
        n_mut = len(self.fake_calls(mutating=True))
        os.chmod(self.personal, 0o500)
        self.addCleanup(os.chmod, self.personal, 0o700)
        r = self.call(str(self.personal), "personal")
        self.assertEqual(r.returncode, 8, r.stderr)
        doc = r.json()
        self.assert_schema(doc)
        self.assertEqual((doc["untrusted"], doc["switched"], doc["live"]), ([str(folder)], [], []))
        self.assertEqual(config.read_bytes(), before)
        self.assertEqual(len(self.fake_calls(mutating=True)), n_mut)
        self.assertEqual((self.launch_record(aid), self.meta(aid)), (before_rec, before_meta))
        self.assertIn(self.meta(aid)["pane_id"], self.fake_panes())
        self.assertFalse(self.tree_marker().exists())
        self.assertFalse((self.agent_root / aid / "switching.json").exists())

    def test_usage_errors_exit_2(self):
        cases = {
            "unknown flag": ["switch-profile", "--root", ROOT_SID, "--config-dir", "", "--bogus", "--json"],
            "missing root": ["switch-profile", "--config-dir", "", "--target-name", "personal", "--json"],
            "missing config dir": ["switch-profile", "--root", ROOT_SID, "--json"],
            "bad working timeout": ["switch-profile", "--root", ROOT_SID, "--config-dir", "", "--working-timeout",
                                    "x"],
            "bad hold pid": ["switch-profile", "--root", ROOT_SID, "--config-dir", "", "--hold-pid", "x"],
        }
        for name, argv in cases.items():
            with self.subTest(name):
                r = self.run_cli(*argv, env=self.henv)
                self.assertEqual(r.returncode, 2, r.stderr)

    def test_new_flags(self):
        sleeper = self.sleeper()
        r = self.run_cli(*consumer_argv("", "personal", False), "--hold-pid", str(sleeper.pid),
                         "--working-timeout", "30", env=self.henv, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assert_schema(r.json())
        self.assertTrue(self.tree_marker().exists())
        r = self.run_cli("switch-profile", "--root", ROOT_SID, "--release", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertFalse(self.tree_marker().exists())
        r = self.run_cli("switch-profile", "--root", ROOT_SID, "--release", "--json", env=self.henv)
        self.assertEqual((r.returncode, r.json()), (0, {"released": ROOT_SID}))
        help_text = self.run_cli("switch-profile", "--help", env=self.henv).stdout
        for flag in ("--hold-pid", "--release", "--working-timeout"):
            self.assertIn(flag, help_text)

    def test_failed_entries_carry_fallback_or_dead(self):
        aid = self.spawn("worker")
        (self.agent_root / aid / "result.json").unlink()
        self.fake_set(agent_start_error_times=1)
        doc = self.call("", "personal").json()
        self.assert_schema(doc)
        self.assertEqual([(e["id"], e["fallback"]) for e in doc["failed"]], [(aid, "previous profile")])
        self.assertIsInstance(doc["failed"][0]["error"], str)
        self.assertEqual(doc["live"], [aid])
        self.fake_set(agent_start_error={"code": "boom", "message": "kaput"})
        doc = self.call("", "personal").json()
        self.assertEqual([(e["id"], e["dead"]) for e in doc["failed"]], [(aid, True)])
        self.assertEqual(doc["live"], [])

    def test_empty_config_dir_means_unset(self):
        aid = self.spawn("worker", env=self.herdr_env(CLAUDE_CODE_SESSION_ID=ROOT_SID,
                                                     CLAUDE_CONFIG_DIR=str(self.work), **FAST))
        n = len(self.calls())
        r = self.call("", "personal")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([e["id"] for e in r.json()["switched"]], [aid])
        tab_creates = [c["argv"] for c in self.calls()[n:] if c["argv"][:2] == ["tab", "create"]]
        self.assertTrue(tab_creates)
        for argv in tab_creates:
            self.assertFalse([a for a in argv if a.startswith("CLAUDE_CONFIG_DIR=")], argv)
        self.assertNotIn("CLAUDE_CONFIG_DIR", self.launch_record(aid)["env"])


if __name__ == "__main__":
    unittest.main()
