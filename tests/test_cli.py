import json
import os
import shlex
import subprocess
import sys
import time
import unittest

from _base import CLI, LIB, IsolatedTestCase
from _t1base import T1TestCase


class CliTestCase(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.henv = self.herdr_env()

    def agent_dirs(self):
        return sorted(p.name for p in self.agent_root.iterdir()) if self.agent_root.exists() else []

    def spawn(self, *args, prompt="hello", env=None):
        r = self.run_cli("spawn", "worker", "--prompt", prompt, *args, env=env or self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def meta(self, aid):
        return json.loads((self.agent_root / aid / "meta.json").read_text(encoding="utf-8"))


class RunTest(CliTestCase):
    def test_read_only_env_marker(self):
        for args, marked in ((("plan",), True), (("explore",), True), (("worker", "--read-only"), True),
                             (("worker",), False)):
            with self.subTest(args=args):
                r = self.run_cli("run", *args, "--prompt", "x", env=self.henv)
                self.assertEqual(r.returncode, 0, r.stderr)
                create = [c for c in self.fake_calls() if c[:2] == ["tab", "create"]][-1]
                self.assertEqual("HERDR_AGENT_READ_ONLY=1" in create, marked)

    def test_read_only_env_override_rejected(self):
        for kv in ("HERDR_AGENT_READ_ONLY=1", "herdr_agent_read_only=1"):
            with self.subTest(kv):
                r = self.run_cli("run", "worker", "--prompt", "x", "--env", kv, env=self.henv)
                self.assertEqual(r.returncode, 2)
                self.assertIn("reserved", r.stderr)
                self.assertFalse([c for c in self.fake_calls() if c[:2] == ["tab", "create"]])

    def test_run_happy_path(self):
        r = self.run_cli("run", "worker", "--prompt", "do it", "--model", "haiku", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "RESULT: do it\n")
        self.assertIn("status=done", r.stderr)
        self.assertEqual(self.agent_dirs(), [])
        self.assertEqual(self.fake_tabs(), {})
        create = next(c for c in self.fake_calls() if c[:2] == ["tab", "create"])
        self.assertIn(f"CLAUDE_CONFIG_DIR={self.claude_dir}", create)
        self.assertIn("HERDR_AGENT_DEPTH=1", create)
        self.assertIn("--no-focus", create)
        start = next(c for c in self.fake_calls() if c[:2] == ["agent", "start"])
        claude_args = start[start.index("--") + 1:]
        self.assertEqual(claude_args[claude_args.index("--model") + 1], "haiku")
        self.assertEqual(claude_args[claude_args.index("--effort") + 1], "medium")
        self.assertEqual(claude_args[claude_args.index("--permission-mode") + 1], "auto")

    def create_call(self, **env):
        r = self.run_cli("run", "worker", "--prompt", "x", env=self.herdr_env(**env))
        self.assertEqual(r.returncode, 0, r.stderr)
        return next(c for c in self.fake_calls() if c[:2] == ["tab", "create"])

    def test_root_session_id_falls_back_to_spawner_session(self):
        create = self.create_call(CLAUDE_CODE_SESSION_ID="sess-root")
        self.assertIn("HERDR_ROOT_SESSION_ID=sess-root", create)
        self.assertIn("HERDR_PARENT_SESSION_ID=sess-root", create)

    def test_root_session_id_inherited(self):
        create = self.create_call(CLAUDE_CODE_SESSION_ID="sess-mid", HERDR_ROOT_SESSION_ID="sess-root")
        self.assertIn("HERDR_ROOT_SESSION_ID=sess-root", create)
        self.assertIn("HERDR_PARENT_SESSION_ID=sess-mid", create)

    def test_herdr_agent_and_vault_env_forwarded(self):
        create = self.create_call(AGENT_VAULT_DIR="/v/a", CLAUDE_VAULT_DIR="/v/c")
        self.assertTrue(any(a.startswith("HERDR_AGENT=") and a.endswith("herdr-agent") for a in create), create)
        self.assertIn("AGENT_VAULT_DIR=/v/a", create)
        self.assertIn("CLAUDE_VAULT_DIR=/v/c", create)

    def test_vault_env_not_forwarded_when_unset(self):
        create = self.create_call()
        self.assertFalse(any(a.startswith(("AGENT_VAULT_DIR=", "CLAUDE_VAULT_DIR=")) for a in create), create)

    def test_run_keep_files_and_tab(self):
        r = self.run_cli("run", "worker", "--prompt", "x", "--keep", "--json", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = json.loads(r.stdout)
        self.assertEqual(doc["status"], "done")
        self.assertEqual(doc["result"], "RESULT: x")
        self.assertEqual(len(self.fake_tabs()), 1)
        self.assertEqual(self.agent_dirs(), [doc["id"]])

    def test_settings_stop_hook_command(self):
        aid = self.spawn()
        settings = json.loads((self.agent_root / aid / "settings.json").read_text(encoding="utf-8"))
        hook = settings["hooks"]["Stop"][0]["hooks"][0]
        self.assertEqual(hook["timeout"], 30)
        self.assertEqual(shlex.split(hook["command"]), [sys.executable, str(CLI), "hook", "stop"])

    def test_prompt_file_and_stdin(self):
        f = self.root / "p.md"
        f.write_text("from file", encoding="utf-8")
        r = self.run_cli("run", "w", "--prompt-file", str(f), env=self.henv)
        self.assertEqual(r.stdout, "RESULT: from file\n")
        r = self.run_cli("run", "w", "--prompt", "-", env=self.henv, stdin="from stdin")
        self.assertEqual(r.stdout, "RESULT: from stdin\n")

    def test_empty_prompt_is_usage_error(self):
        r = self.run_cli("run", "w", "--prompt", "  ", env=self.henv)
        self.assertEqual(r.returncode, 2)
        self.assertIn("empty prompt", r.stderr)

    def test_outside_herdr(self):
        r = self.run_cli("run", "w", "--prompt", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("HERDR_ENV", r.stderr)


class GateTest(CliTestCase):
    def test_depth_limit(self):
        r = self.run_cli("spawn", "w", "--prompt", "x", env=self.herdr_env(HERDR_AGENT_DEPTH="2"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("depth limit", r.stderr)

    def test_no_delegate_permission(self):
        r = self.run_cli("spawn", "w", "--prompt", "x", env=self.herdr_env(HERDR_AGENT_DEPTH="1"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("--delegate", r.stderr)

    def test_delegate_at_limit(self):
        env = self.herdr_env(HERDR_AGENT_DEPTH="1", HERDR_AGENT_MAY_DELEGATE="1")
        r = self.run_cli("spawn", "w", "--prompt", "x", "--delegate", env=env)
        self.assertEqual(r.returncode, 2)
        aid = self.spawn(env=env)
        self.assertEqual(self.meta(aid)["depth"], 2)

    def test_delegate_env(self):
        aid = self.spawn("--delegate")
        create = next(c for c in self.fake_calls() if c[:2] == ["tab", "create"])
        self.assertIn("HERDR_AGENT_MAY_DELEGATE=1", create)
        self.assertTrue(self.meta(aid)["delegate"])

    def test_env_validation(self):
        for bad, needle in (("NOEQUALS", "KEY=VAL"), ("1X=y", "KEY=VAL"), ("HERDR_X=1", "reserved")):
            r = self.run_cli("spawn", "w", "--prompt", "x", "--env", bad, env=self.henv)
            self.assertEqual(r.returncode, 2, bad)
            self.assertIn(needle, r.stderr)
        self.spawn("--env", "FOO=bar baz")
        create = next(c for c in self.fake_calls() if c[:2] == ["tab", "create"])
        self.assertIn("FOO=bar baz", create)

    def test_untrusted_cwd(self):
        work = self.root / "work"
        work.mkdir()
        (self.claude_dir / ".claude.json").write_text(json.dumps({"projects": {"/elsewhere": {
            "hasTrustDialogAccepted": True}}}), encoding="utf-8")
        r = self.run_cli("spawn", "w", "--prompt", "x", "--cwd", str(work), env=self.henv)
        self.assertEqual(r.returncode, 3)
        self.assertIn(f"CLAUDE_CONFIG_DIR={self.claude_dir} claude", r.stderr)
        self.assertEqual(self.fake_calls(mutating=True), [])
        (self.claude_dir / ".claude.json").write_text(json.dumps({"projects": {str(self.root): {
            "hasTrustDialogAccepted": True}}}), encoding="utf-8")
        self.spawn("--cwd", str(work))

    def test_nested_repo_auto_trusted(self):
        repo = self.root / "work" / "repo"
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        config = self.claude_dir / ".claude.json"
        config.write_text(json.dumps({"projects": {str(self.root / "work"): {
            "hasTrustDialogAccepted": True}}}), encoding="utf-8")
        env = {k: v for k, v in self.henv.items() if k != "HERDR_AGENT_AUTO_TRUST"}
        r = self.run_cli("spawn", "w", "--prompt", "x", "--cwd", str(repo), env={**env, "HERDR_AGENT_AUTO_TRUST": "off"})
        self.assertEqual(r.returncode, 3)
        self.assertNotIn(str(repo), json.loads(config.read_text())["projects"])
        r = self.run_cli("spawn", "w", "--prompt", "x", "--cwd", str(repo), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"auto-trusted {repo} (parent {self.root / 'work'} is trusted)", r.stderr)
        self.assertTrue(json.loads(config.read_text())["projects"][str(repo)]["hasTrustDialogAccepted"])

    def test_missing_cwd(self):
        r = self.run_cli("spawn", "w", "--prompt", "x", "--cwd", str(self.root / "nope"), env=self.henv)
        self.assertEqual(r.returncode, 2)

    def test_no_workspace(self):
        env = dict(self.henv)
        del env["HERDR_WORKSPACE_ID"]
        r = self.run_cli("spawn", "w", "--prompt", "x", env=env)
        self.assertEqual(r.returncode, 2)


class KindGateTest(CliTestCase):
    def agent_env(self, kind, depth="1", **extra):
        return self.herdr_env(HERDR_AGENT_DEPTH=depth, HERDR_AGENT_KIND=kind, HERDR_AGENT_ID=f"{kind}-aaaaaa",
                              **extra)

    def test_allow_list_rejections(self):
        for parent, args, needle in (
                ("planner", ("planner", "--kind", "planner"),
                 "planner may not launch planner "
                 "(allowed: research, design, critic, test-strategy, reproducer, vault, readonly)"),
                ("implementer", ("ts", "--kind", "test-strategy"), "implementer may not launch test-strategy"),
                ("planner", ("tr", "--kind", "test-review"), "planner may not launch test-review"),
                ("test-review", ("v", "--kind", "verifier"), "test-review may not launch verifier"),
                ("test-review", ("w", "--kind", "writer"), "test-review may not launch writer"),
                ("implementer", ("explore",), "implementer may not launch readonly"),
                ("writer", ("explore",), "writer may not launch readonly (allowed: none)"),
                ("verify", ("w", "--kind", "writer"), "verify may not launch writer"),
                ("reproducer", ("w", "--kind", "writer"), "reproducer may not launch writer"),
                ("triage", ("reproduce", "--kind", "reproducer"), "triage may not launch reproducer"),
                ("design", ("reproduce", "--kind", "reproducer"), "design may not launch reproducer"),
                ("critic", ("reproduce", "--kind", "reproducer"), "critic may not launch reproducer"),
                ("verify", ("reproduce", "--kind", "reproducer"), "verify may not launch reproducer")):
            with self.subTest(parent=parent, args=args):
                r = self.run_cli("spawn", *args, "--prompt", "x", env=self.agent_env(parent))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn(needle, r.stderr)
        self.assertFalse([c for c in self.fake_calls() if c[:2] == ["tab", "create"]])
        r = self.run_cli("spawn", "w", "--kind", "writer", "--prompt", "x", env=self.henv)
        self.assertEqual(r.returncode, 2)
        self.assertIn("main may not launch writer", r.stderr)
        for kind in ("test-strategy", "test-review"):
            r = self.run_cli("spawn", "t", "--kind", kind, "--prompt", "x", env=self.henv)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn(f"main may not launch {kind}", r.stderr)

    def test_review_launched_only_by_main(self):
        for parent in ("planner", "implementer", "verify", "review"):
            with self.subTest(parent=parent):
                r = self.run_cli("spawn", "review", "--kind", "review", "--prompt", "x", env=self.agent_env(parent))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn(f"{parent} may not launch review", r.stderr)
        self.assertFalse([c for c in self.fake_calls() if c[:2] == ["tab", "create"]])
        r = self.run_cli("spawn", "review", "--agent", "herdr-agents:review-orchestrator", "--kind", "review",
                         "--prompt", "x", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        meta = self.meta(r.stdout.strip())
        self.assertEqual(meta["kind"], "review")

    def test_review_launches_readonly_and_vault_only(self):
        for kind in ("readonly", "vault"):
            with self.subTest(kind=kind):
                r = self.run_cli("spawn", "x", "--kind", kind, "--prompt", "x", env=self.agent_env("review"))
                self.assertEqual(r.returncode, 0, r.stderr)
        for kind in ("writer", "implementer", "planner", "verifier"):
            with self.subTest(kind=kind):
                r = self.run_cli("spawn", "x", "--kind", kind, "--prompt", "x", env=self.agent_env("review"))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn(f"review may not launch {kind}", r.stderr)

    def test_kind_graph_ignores_numeric_depth(self):
        r = self.run_cli("spawn", "explore", "--kind", "readonly", "--prompt", "x",
                         env=self.agent_env("research", depth="2"))
        self.assertEqual(r.returncode, 0, r.stderr)
        meta = self.meta(r.stdout.strip())
        self.assertEqual((meta["kind"], meta["depth"]), ("readonly", 3))
        aid = self.spawn("--kind", "writer", env=self.agent_env("implementer"))
        start = [c for c in self.fake_calls() if c[:2] == ["agent", "start"]][-1]
        self.assertNotIn("--disallowedTools", start)
        self.assertEqual(self.meta(aid)["parent_agent_id"], "implementer-aaaaaa")

    def test_planner_launches_test_strategy(self):
        r = self.run_cli("spawn", "ts", "--kind", "test-strategy", "--prompt", "x", env=self.agent_env("planner"))
        self.assertEqual(r.returncode, 0, r.stderr)
        meta = self.meta(r.stdout.strip())
        self.assertEqual((meta["kind"], meta["parent_agent_id"]), ("test-strategy", "planner-aaaaaa"))

    def test_implementer_launches_test_review(self):
        r = self.run_cli("spawn", "tr", "--kind", "test-review", "--prompt", "x",
                         env=self.agent_env("implementer"))
        self.assertEqual(r.returncode, 0, r.stderr)
        meta = self.meta(r.stdout.strip())
        self.assertEqual((meta["kind"], meta["parent_agent_id"]), ("test-review", "implementer-aaaaaa"))

    def test_reproducer_launches_verifier(self):
        r = self.run_cli("spawn", "repro-run", "--kind", "verifier", "--prompt", "x",
                         env=self.agent_env("reproducer", depth="2"))
        self.assertEqual(r.returncode, 0, r.stderr)
        meta = self.meta(r.stdout.strip())
        self.assertEqual((meta["kind"], meta["parent_agent_id"]), ("verifier", "reproducer-aaaaaa"))

    def test_explicit_worker_cannot_edit_unless_legacy_policy(self):
        self.spawn("--kind", "worker")
        start = [c for c in self.fake_calls() if c[:2] == ["agent", "start"]][-1]
        self.assertEqual(start[start.index("--disallowedTools") + 1], "Edit,Write,NotebookEdit")
        self.spawn("--kind", "worker", env=self.herdr_env(HERDR_AGENTS_POLICY="legacy"))
        start = [c for c in self.fake_calls() if c[:2] == ["agent", "start"]][-1]
        self.assertNotIn("--disallowedTools", start)

    def test_role_without_kind_keeps_edit_tools_as_in_0_1_2(self):
        for role in ("claude", "worker", "general"):
            with self.subTest(role=role):
                r = self.run_cli("spawn", role, "--prompt", "x", env=self.henv)
                self.assertEqual(r.returncode, 0, r.stderr)
                aid = r.stdout.strip()
                self.assertEqual(self.meta(aid)["kind"], "worker")
                start = [c for c in self.fake_calls() if c[:2] == ["agent", "start"]][-1]
                self.assertNotIn("--disallowedTools", start)
        self.spawn("--read-only")
        start = [c for c in self.fake_calls() if c[:2] == ["agent", "start"]][-1]
        self.assertIn("--disallowedTools", start)

    def test_legacy_parent_children_are_read_only(self):
        env = self.herdr_env(HERDR_AGENT_DEPTH="1", HERDR_AGENT_MAY_DELEGATE="1", HERDR_AGENT_KIND="legacy")
        aid = self.spawn(env=env)
        self.assertEqual(self.meta(aid)["kind"], "readonly")
        self.assertTrue(self.meta(aid)["read_only"])
        r = self.run_cli("spawn", "w", "--kind", "worker", "--prompt", "x", env=env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("legacy may not launch worker", r.stderr)

    def test_kind_env_reserved(self):
        r = self.run_cli("spawn", "w", "--prompt", "x", "--env", "HERDR_AGENT_KIND=planner", env=self.henv)
        self.assertEqual(r.returncode, 2)
        self.assertIn("reserved", r.stderr)

    def test_kind_env_set_for_every_agent(self):
        aid = self.spawn()
        create = [c for c in self.fake_calls() if c[:2] == ["tab", "create"]][-1]
        self.assertIn("HERDR_AGENT_KIND=worker", create)
        self.assertFalse(any(a.startswith(("HERDR_AGENT_INTERACTIVE=", "HERDR_ARTIFACTS_DIR=",
                                           "HERDR_AGENT_PARENT_ID=")) for a in create))
        self.assertFalse(self.meta(aid)["interactive"])

    def test_unknown_kind_and_abbreviations_rejected(self):
        for args in (("--kind", "boss"), ("--kin", "planner"), ("--interact",), ("--artifacts", "x")):
            with self.subTest(args=args):
                r = self.run_cli("spawn", "w", "--prompt", "x", *args, env=self.henv)
                self.assertEqual(r.returncode, 2, r.stderr)
        r = self.run_cli("done", "--stat", "done", "--result-file", "/x", env=self.henv)
        self.assertEqual(r.returncode, 2)

    def test_max_depth_default_still_applies_to_legacy(self):
        env = self.herdr_env(HERDR_AGENT_DEPTH="2", HERDR_AGENT_MAY_DELEGATE="1", HERDR_AGENT_KIND="legacy")
        r = self.run_cli("spawn", "explore", "--prompt", "x", env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("HERDR_AGENT_MAX_DEPTH 2", r.stderr)


class LifecycleTest(CliTestCase):
    def test_spawn_wait_send_close(self):
        aid = self.spawn(prompt="first")
        self.assertRegex(aid, r"^worker-[0-9a-f]{6}$")
        meta = self.meta(aid)
        self.assertEqual(meta["status"], "working")
        self.assertEqual(meta["claude_config_dir"], str(self.claude_dir))
        r = self.run_cli("wait", aid, env=self.henv)
        self.assertEqual((r.returncode, r.stdout), (0, "RESULT: first\n"), r.stderr)
        self.assertEqual(len(self.fake_tabs()), 1)
        r = self.run_cli("send", aid, "--prompt", "second", "--wait", "--close", env=self.henv)
        self.assertEqual((r.returncode, r.stdout), (0, "RESULT: second\n"), r.stderr)
        self.assertEqual(self.fake_tabs(), {})
        self.assertEqual(self.agent_dirs(), [])

    def test_result_status_list_close(self):
        aid = self.spawn(prompt="p")
        r = self.run_cli("result", aid, env=self.henv)
        self.assertEqual(r.stdout, "RESULT: p")
        r = self.run_cli("status", aid, env=self.henv)
        doc = r.json()
        self.assertEqual(doc["live"], "idle")
        self.assertTrue(doc["has_result"])
        rows = self.run_cli("list", "--json", env=self.henv).json()
        self.assertEqual([x["id"] for x in rows], [aid])
        r = self.run_cli("close", aid, "--keep-files", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.fake_tabs(), {})
        self.assertTrue(self.meta(aid)["closed"])
        r = self.run_cli("close", aid, env=self.henv)
        self.assertEqual(r.returncode, 0)
        self.assertIn("nothing", r.stderr)
        self.assertEqual(self.agent_dirs(), [])
        self.assertIn("no herdr agents", self.run_cli("list", env=self.henv).stdout)

    def test_close_only_our_pane_in_shared_tab(self):
        aid = self.spawn()
        meta = self.meta(aid)
        self.fake_add_pane("w1:pUSER", meta["tab_id"])
        self.run_cli("close", aid, env=self.henv)
        self.assertIn(meta["tab_id"], self.fake_tabs())
        self.assertEqual(list(self.fake_panes()), ["w1:pUSER"])

    def test_unknown_agent(self):
        r = self.run_cli("wait", "nope-000000", env=self.henv)
        self.assertEqual(r.returncode, 1)
        self.assertIn("unknown agent", r.stderr)
        r = self.run_cli("result", "nope-000000")
        self.assertEqual(r.returncode, 1)

    def test_no_result_yet(self):
        self.fake_set(auto_result=False)
        aid = self.spawn()
        r = self.run_cli("result", aid, env=self.henv)
        self.assertEqual(r.returncode, 6)
        r = self.run_cli("wait", aid, "--timeout", "1", env=self.henv)
        self.assertEqual(r.returncode, 4)
        self.assertEqual(self.meta(aid)["status"], "timeout")
        r = self.run_cli("close", aid, env=self.henv)
        self.assertEqual(r.returncode, 1)
        self.assertIn("still working", r.stderr)
        self.assertEqual(self.run_cli("close", aid, "--force", env=self.henv).returncode, 0)

    def test_dead_agent(self):
        aid = self.spawn()
        state = self.fake_read()
        state["panes"] = {}
        state["tabs"] = {}
        self.fake_write(state)
        meta = self.meta(aid)
        meta["last_prompt_at_ns"] = time.time_ns()
        (self.agent_root / aid / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        r = self.run_cli("wait", aid, env=self.henv)
        self.assertEqual(r.returncode, 5)
        self.assertIn("tab/pane was closed", r.stderr)


class BlockedTest(CliTestCase):
    def test_start_blocked(self):
        self.fake_set(start_blocked=True)
        r = self.run_cli("run", "w", "--prompt", "x", env=self.henv)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("trust the files", r.stderr)
        self.assertIn(" keys w-", r.stderr)
        self.assertIn(str(CLI), r.stderr)
        self.assertEqual(len(self.fake_tabs()), 1)
        aid = self.agent_dirs()[0]
        self.assertEqual(self.meta(aid)["status"], "blocked")

    def test_agent_start_error_closes_tab(self):
        self.fake_set(agent_start_error={"code": "boom", "message": "kaput"})
        r = self.run_cli("run", "w", "--prompt", "x", env=self.henv)
        self.assertEqual(r.returncode, 1)
        self.assertIn("agent start failed", r.stderr)
        self.assertEqual(self.fake_tabs(), {})
        aid = self.agent_dirs()[0]
        self.assertTrue((self.agent_root / aid / "start-failure.txt").exists())
        self.assertEqual(self.meta(aid)["status"], "error")

    def test_tab_create_error(self):
        self.fake_set(tab_create_error={"code": "workspace_not_found", "message": "no"})
        r = self.run_cli("spawn", "w", "--prompt", "x", env=self.henv)
        self.assertEqual(r.returncode, 1)
        self.assertIn("tab create failed", r.stderr)

    def test_slow_shell(self):
        self.fake_set(shell_ready_after=3)
        r = self.run_cli("run", "w", "--prompt", "x", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)


class ApiErrorTest(CliTestCase):
    def test_auto_continue_recovers(self):
        self.fake_set(api_error_first_turn=True)
        r = self.run_cli("run", "w", "--prompt", "x", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("RESULT: continue"))
        self.assertIn("auto_continue: sent after API error", r.stderr)
        prompts = [c for c in self.fake_calls() if c[:2] == ["agent", "prompt"]]
        self.assertEqual(len(prompts), 2)

    def test_api_error_session_gone_exit_7(self):
        self.fake_set(api_error_first_turn=True)
        aid = self.spawn()
        state = self.fake_read()
        state["panes"], state["tabs"] = {}, {}
        self.fake_write(state)
        r = self.run_cli("wait", aid, env=self.henv)
        self.assertEqual(r.returncode, 7, r.stderr)
        self.assertIn("session is gone", r.stderr)
        self.assertIn(f"CLAUDE_CONFIG_DIR={self.claude_dir} claude --resume", r.stderr)
        self.assertEqual(self.meta(aid)["status"], "api_error")


class GcTest(CliTestCase):
    def make_old(self, name, meta=True):
        d = self.agent_root / name
        d.mkdir(parents=True)
        if meta:
            (d / "meta.json").write_text(json.dumps({"id": name, "status": "done", "pane_id": "w1:pGONE",
                                                     "updated_at": 1000}), encoding="utf-8")
        os.utime(d, (1000, 1000))
        return d

    def test_gc_dry_run_and_real(self):
        gone = self.make_old("old-000001")
        nometa = self.make_old("old-000002", meta=False)
        r = self.run_cli("gc", "--dry-run", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("remove old-000001 (done, tab gone)", r.stdout)
        self.assertIn("remove old-000002 (no meta)", r.stdout)
        self.assertTrue(gone.exists() and nometa.exists())
        self.assertEqual(self.fake_calls(mutating=True), [])
        self.run_cli("gc", env=self.henv)
        self.assertFalse(gone.exists() or nometa.exists())

    def test_gc_keeps_recent_and_live(self):
        aid = self.spawn()
        r = self.run_cli("gc", "--older-than", "0", "--dry-run", "--close-idle", env=self.henv)
        self.assertIn(f"close {aid}", r.stdout)
        r = self.run_cli("gc", env=self.henv)
        self.assertEqual(r.stdout, "")
        self.assertEqual(self.agent_dirs(), [aid])


class MiscTest(CliTestCase):
    def test_path_and_version(self):
        r = self.run_cli("path")
        self.assertEqual(r.stdout.strip(), str(CLI))
        r = self.run_cli("path", env=self.make_env(HERDR_AGENT_BIN="/x/bin/herdr-agent"))
        self.assertEqual(r.stdout.strip(), "/x/bin/herdr-agent")
        doc = self.run_cli("version", "--json").json()
        self.assertEqual(set(doc), {"version", "integration"})
        self.assertEqual(doc["integration"], 3)
        self.assertIn("herdr-agents", self.run_cli("version").stdout)

    def test_unknown_hook_never_blocks(self):
        r = self.run_cli("hook", "bogus")
        self.assertEqual(r.returncode, 1)

    def test_help_lists_render_and_post_write(self):
        r = self.run_cli("--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"(?m)^    render\s")
        self.assertIn("post-write", r.stdout)
        r = self.run_cli("render", "--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--title", r.stdout)
        self.assertIn("--project", r.stdout)

    def test_herdr_route_usage(self):
        self.assertEqual(self.run_cli("herdr", "bogus").returncode, 2)


class LaunchesIntegrationTest(CliTestCase):
    def test_spawn_records_and_close_forgets(self):
        try:
            sys.path.insert(0, str(CLI.parent.parent / "lib"))
            import herdragent.launches  # noqa: F401
        except ImportError:
            self.skipTest("launches.py not available yet")
        finally:
            sys.path.pop(0)
        aid = self.spawn()
        sid = self.meta(aid)["session_id"]
        rec_path = self.state_dir / "launches" / f"{sid}.json"
        self.assertTrue(rec_path.exists(), list(self.state_dir.rglob("*")))
        self.assertTrue((self.state_dir / "cli.json").exists())
        self.run_cli("close", aid, env=self.henv)
        self.assertFalse(rec_path.exists())


class TreeSwitchRefusalTest(CliTestCase):
    ROOT = "sess-root"

    def setUp(self):
        super().setUp()
        self.target = self.root / "personal"
        self.target.mkdir()
        self.henv = self.herdr_env(CLAUDE_CODE_SESSION_ID=self.ROOT)
        self.path = self.state_dir / "switching" / f"{self.ROOT}.json"
        sys.path.insert(0, str(LIB))
        from herdragent import results
        self.marker = {"root_session_id": self.ROOT, "target_config_dir": str(self.target),
                       "started_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
                       "by_pid": os.getpid(), "by_pid_start": results.pid_start(os.getpid())}

    def write_marker(self, doc=None, text=None):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(text if text is not None else json.dumps(doc or self.marker), encoding="utf-8")

    def assert_refused(self, env):
        r = self.run_cli("run", "worker", "--prompt", "x", env=env)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn(f"a profile switch of this session tree is in progress (to {self.target})", r.stderr)
        self.assertIn("run this command again after the relaunch prompt", r.stderr)
        self.assertEqual(self.agent_dirs(), [])
        self.assertFalse([c for c in self.fake_calls() if c[:2] == ["tab", "create"]])

    def test_run_on_the_old_profile_is_refused(self):
        self.write_marker()
        self.assert_refused(self.henv)
        self.assert_refused(self.herdr_env(HERDR_ROOT_SESSION_ID=self.ROOT, CLAUDE_CODE_SESSION_ID="child-sess"))

    def test_run_on_the_target_profile_passes(self):
        self.write_marker()
        env = self.herdr_env(CLAUDE_CODE_SESSION_ID=self.ROOT, CLAUDE_CONFIG_DIR=str(self.target))
        r = self.run_cli("run", "worker", "--prompt", "x", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_default_profile_target(self):
        self.write_marker(dict(self.marker, target_config_dir=""))
        r = self.run_cli("run", "worker", "--prompt", "x", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_cli("run", "worker", "--prompt", "x",
                         env=self.herdr_env(CLAUDE_CODE_SESSION_ID=self.ROOT, CLAUDE_CONFIG_DIR=str(self.target)))
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_other_tree_is_not_refused(self):
        self.write_marker()
        r = self.run_cli("run", "worker", "--prompt", "x", env=self.herdr_env(CLAUDE_CODE_SESSION_ID="other-root"))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_invalid_markers_do_not_block(self):
        dead = subprocess.Popen(["true"])
        dead.wait()
        cases = {
            "corrupt": "{not json",
            "empty": "",
            "foreign root": json.dumps(dict(self.marker, root_session_id="other")),
            "dead pid": json.dumps(dict(self.marker, by_pid=dead.pid)),
            "reused pid": json.dumps(dict(self.marker, by_pid_start="Mon Jan  1 00:00:00 2001")),
            "stale": json.dumps(dict(self.marker, started_at="2000-01-01T00:00:00+00:00")),
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.write_marker(text=text)
                r = self.run_cli("run", "worker", "--prompt", "x", env=self.henv)
                self.assertEqual(r.returncode, 0, r.stderr)


class ReviewDoneTest(T1TestCase):
    def test_fixes_needed_checks_fix_tasks_format(self):
        aid = self.spawn("review", "--kind", "review")
        review_md = self.write_file("review-1.md", "# Review 1: x\n")
        no_source = self.write_file("fix-tasks-1.md", REVIEW_FIX_TASKS.replace("- **Source finding:** C1: rename\n", ""))
        r = self.done(aid, "fixes_needed", no_source, f"review={review_md}")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("Source finding", r.stderr)
        self.assertFalse((self.agent_root / aid / "done.json").exists())
        good = self.write_file("fix-tasks-2.md", REVIEW_FIX_TASKS)
        r = self.done(aid, "fixes_needed", good, f"review={review_md}")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_other_statuses_take_any_markdown(self):
        for status in ("approved", "needs_plan", "cancelled"):
            with self.subTest(status=status):
                aid = self.spawn("review", "--kind", "review")
                r = self.done(aid, status, self.write_file(f"review-{status}.md", "# Review\n"))
                self.assertEqual(r.returncode, 0, r.stderr)
        aid = self.spawn("review", "--kind", "review")
        r = self.done(aid, "passed", self.write_file("review-x.md", "# Review\n"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("not allowed for kind review", r.stderr)


REVIEW_FIX_TASKS = """# Review fixes 1

## Context
From review-1.md.

## Tasks

### T1 Rename helper
- **Repo:** /abs/repo
- **Files:** a.py
- **Depends on:** —
- **Model/effort:** sonnet medium
- **Steps:** rename
- **Acceptance:** renamed
- **Source finding:** C1: rename

## Verification
Run tests.
"""


if __name__ == "__main__":
    unittest.main()
