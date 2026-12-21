import itertools
import json
import os
import sys
import unittest

from _base import CLI, LIB, IsolatedTestCase

sys.path.insert(0, str(LIB))


class SessionStartInjectTest(IsolatedTestCase):
    def env_for(self, herdr, depth, orchestrator, sdk, **extra):
        env = self.herdr_env() if herdr else self.make_env()
        env["HERDR_AGENTS_RECORD"] = "off"
        if depth:
            env["HERDR_AGENT_DEPTH"] = str(depth)
        if not orchestrator:
            env["CLAUDE_ORCHESTRATOR"] = "off"
        if sdk:
            env["CLAUDE_CODE_ENTRYPOINT"] = "sdk-py"
        env.update(extra)
        return env

    def test_matrix(self):
        for herdr, depth, orch, sdk, agent_id, source in itertools.product(
                (False, True), (0, 1), (True, False), (False, True), (False, True), ("startup", "resume")):
            with self.subTest(herdr=herdr, depth=depth, orch=orch, sdk=sdk, agent_id=agent_id, source=source):
                payload = {"session_id": "s1", "source": source, "cwd": str(self.root)}
                if agent_id:
                    payload["agent_id"] = "a1"
                r = self.run_hook("session-start", payload, env=self.env_for(herdr, depth, orch, sdk))
                self.assertEqual(r.returncode, 0, r.stderr)
                expected = source == "startup" and depth == 0 and not sdk and not agent_id and (herdr or orch)
                if not expected:
                    self.assertEqual(r.stdout, "")
                    continue
                out = r.json()
                self.assertEqual(set(out), {"hookSpecificOutput"})
                hso = out["hookSpecificOutput"]
                self.assertEqual(set(hso), {"hookEventName", "additionalContext"})
                self.assertEqual(hso["hookEventName"], "SessionStart")
                text = hso["additionalContext"]
                self.assertEqual("# Herdr sub-agents" in text, herdr)
                self.assertNotIn("{{HERDR_AGENT}}", text)
                self.assertIn(str(CLI), text)

    def test_clear_and_compact_inject(self):
        for source in ("clear", "compact"):
            r = self.run_hook("session-start", {"session_id": "s1", "source": source},
                              env=self.env_for(True, 0, True, False))
            self.assertIn("additionalContext", r.json()["hookSpecificOutput"])

    def test_agent_type_blocks_injection(self):
        r = self.run_hook("session-start", {"session_id": "s1", "source": "startup", "agent_type": "Explore"},
                          env=self.env_for(True, 0, True, False))
        self.assertEqual(r.stdout, "")

    def test_master_switch_off(self):
        r = self.run_hook("session-start", {"session_id": "s1", "source": "startup"},
                          env=self.env_for(True, 0, True, False, HERDR_AGENTS="off"))
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_garbage_stdin(self):
        for data in ("not json", "[1,2]", "{"):
            r = self.run_hook("session-start", data, env=self.env_for(True, 0, True, False))
            self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_empty_stdin_still_injects(self):
        r = self.run_hook("session-start", "", env=self.env_for(False, 0, True, False))
        self.assertIn("additionalContext", r.json()["hookSpecificOutput"])


class SessionStartEnvFileTest(IsolatedTestCase):
    def test_export_written_once(self):
        env_file = self.root / "claude-env"
        env = self.herdr_env(CLAUDE_ENV_FILE=str(env_file), HERDR_AGENTS_RECORD="off")
        for _ in range(3):
            r = self.run_hook("session-start", {"session_id": "s1", "source": "startup"}, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
        lines = env_file.read_text().splitlines()
        self.assertEqual(lines, [f"export HERDR_AGENT={CLI}"])

    def test_no_export_outside_herdr(self):
        env_file = self.root / "claude-env"
        self.run_hook("session-start", {"session_id": "s1", "source": "startup"},
                      env=self.make_env(CLAUDE_ENV_FILE=str(env_file)))
        self.assertFalse(env_file.exists())

    def test_export_on_resume_and_subagent(self):
        env_file = self.root / "claude-env"
        env = self.herdr_env(CLAUDE_ENV_FILE=str(env_file), HERDR_AGENTS_RECORD="off", HERDR_AGENT_DEPTH="1")
        self.run_hook("session-start", {"session_id": "s1", "source": "resume"}, env=env)
        self.assertIn("export HERDR_AGENT=", env_file.read_text())


class SessionStartRecordTest(IsolatedTestCase):
    def launches(self):
        d = self.state_dir / "launches"
        if not d.is_dir():
            return {}
        return {p.stem: json.loads(p.read_text()) for p in d.glob("*.json")}

    def record(self, sid="s1", source="startup", **env_extra):
        env = self.herdr_env(**env_extra)
        r = self.run_hook("session-start", {"session_id": sid, "source": source, "cwd": str(self.root)}, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_records_from_process_info(self):
        self.fake_add_pane("w1:p1", process_argv=["claude", "--model", "opus", "--effort", "high", "fix it"])
        self.record()
        recs = self.launches()
        self.assertEqual(set(recs), {"s1"})
        rec = recs["s1"]
        self.assertEqual(rec["kind"], "session")
        self.assertEqual(rec["args"], ["--model", "opus", "--effort", "high"])
        self.assertEqual((rec["pane_id"], rec["workspace_id"], rec["tab_id"]), ("w1:p1", "w1", "w1:t1"))
        self.assertEqual(rec["cwd"], str(self.root))
        self.assertIn(["pane", "process-info", "--pane", "w1:p1"], self.fake_calls())
        self.assertEqual(self.fake_calls(mutating=True), [])

    def test_records_on_resume_source(self):
        self.fake_add_pane("w1:p1", process_argv=["/opt/bin/claude", "--resume", "s1", "--model", "sonnet"])
        self.record(source="resume")
        self.assertEqual(self.launches()["s1"]["args"], ["--model", "sonnet"])

    def test_not_needed_without_flags(self):
        self.fake_add_pane("w1:p1", process_argv=["claude"])
        self.record()
        self.assertEqual(self.launches(), {})

    def test_print_session_not_recorded(self):
        self.fake_add_pane("w1:p1", process_argv=["claude", "-p", "--model", "opus", "hi"])
        self.record()
        self.assertEqual(self.launches(), {})

    def test_supersede_by_pane(self):
        self.fake_add_pane("w1:p1", process_argv=["claude", "--model", "opus"])
        self.record("old")
        self.assertEqual(set(self.launches()), {"old"})
        self.record("new")
        self.assertEqual(set(self.launches()), {"new"})
        state = self.fake_read()
        state["panes"]["w1:p1"]["process_argv"] = ["claude"]
        self.fake_write(state)
        self.record("newest")
        self.assertEqual(self.launches(), {})

    def test_profile_config_dir_recorded(self):
        profile = self.home / ".claude-work"
        self.fake_add_pane("w1:p1", process_argv=["claude", "--model", "opus"])
        self.record(CLAUDE_CONFIG_DIR=str(profile))
        rec = self.launches()["s1"]
        self.assertEqual(rec["claude_config_dir"], str(profile))
        self.assertEqual(rec["env"].get("CLAUDE_CONFIG_DIR"), str(profile))

    def test_default_config_dir_not_carried(self):
        self.fake_add_pane("w1:p1", process_argv=["claude", "--model", "opus"])
        self.record()
        rec = self.launches()["s1"]
        self.assertFalse(rec["claude_config_dir"])
        self.assertNotIn("CLAUDE_CONFIG_DIR", rec["env"])

    def test_behaviour_env_only_session_recorded(self):
        self.fake_add_pane("w1:p1", process_argv=["claude"])
        self.record(CLAUDE_ORCHESTRATOR="off", HERDR_AGENTS_RESTORE_GRACE_S="5", UNRELATED="x")
        rec = self.launches()["s1"]
        want = {"CLAUDE_ORCHESTRATOR": "off", "HERDR_AGENTS_RESTORE_GRACE_S": "5"}
        self.assertEqual(rec["args"], [])
        self.assertIsNone(rec["marker"])
        self.assertEqual(rec["env"], want)
        self.assertEqual(rec["match_env"], want)

    def test_behaviour_env_carried_with_flags(self):
        self.fake_add_pane("w1:p1", process_argv=["claude", "--model", "opus"])
        self.record(HERDR_AGENT_MAX_DEPTH="3", HERDR_AGENT_AUTO_TRUST="1")
        rec = self.launches()["s1"]
        self.assertEqual(rec["env"], {"HERDR_AGENT_MAX_DEPTH": "3", "HERDR_AGENT_AUTO_TRUST": "1"})
        self.assertNotIn("match_env", rec)

    def test_skipped_for_agents_sdk_and_opt_out(self):
        self.fake_add_pane("w1:p1", process_argv=["claude", "--model", "opus"])
        for extra in ({"HERDR_AGENT_ID": "general-abc123"}, {"CLAUDE_CODE_ENTRYPOINT": "sdk-ts"},
                      {"HERDR_AGENTS_RECORD": "off"}, {"HERDR_AGENTS": "off"}):
            with self.subTest(extra=extra):
                self.record(**extra)
                self.assertEqual(self.launches(), {})
                self.assertNotIn(["pane", "process-info", "--pane", "w1:p1"], self.fake_calls())

    def test_not_recorded_outside_herdr(self):
        env = self.make_env(HERDR_PANE_ID="w1:p1", CLAUDE_ORCHESTRATOR="off")
        self.fake_add_pane("w1:p1", process_argv=["claude", "--model", "opus"])
        self.run_hook("session-start", {"session_id": "s1", "source": "startup"}, env=env)
        self.assertEqual(self.launches(), {})

    def test_herdr_failure_never_raises(self):
        env = self.herdr_env(CLAUDE_ORCHESTRATOR="off", HERDR_BIN_PATH=str(self.root / "missing-herdr"))
        r = self.run_hook("session-start", {"session_id": "s1", "source": "startup"}, env=env)
        self.assertEqual(r.returncode, 0)
        self.assertIn("# Herdr sub-agents", r.json()["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("Traceback", r.stderr)


class SessionEndTest(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.fake_add_pane("w1:p1", process_argv=["claude", "--model", "opus"])
        env = self.herdr_env(CLAUDE_ORCHESTRATOR="off")
        r = self.run_hook("session-start", {"session_id": "s1", "source": "startup", "cwd": str(self.root)}, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.path = self.state_dir / "launches" / "s1.json"
        self.assertTrue(self.path.exists())

    def end(self, reason, sid="s1", **env_extra):
        r = self.run_hook("session-end", {"session_id": sid, "reason": reason, "hook_event_name": "SessionEnd"},
                          env=self.herdr_env(**env_extra))
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        return json.loads(self.path.read_text())

    def test_user_exit_marks_ended(self):
        for reason in ("prompt_input_exit", "logout"):
            with self.subTest(reason):
                rec = self.end(reason)
                self.assertEqual(rec["ended_reason"], reason)
                self.assertIn("ended_at", rec)

    def test_other_reasons_keep_record(self):
        for reason in ("other", "clear", "resume", None):
            with self.subTest(reason):
                self.assertNotIn("ended_at", self.end(reason))

    def test_resume_clears_ended(self):
        self.end("prompt_input_exit")
        env = self.herdr_env(CLAUDE_ORCHESTRATOR="off")
        self.run_hook("session-start", {"session_id": "s1", "source": "resume", "cwd": str(self.root)}, env=env)
        self.assertNotIn("ended_at", json.loads(self.path.read_text()))

    def test_agent_and_off_and_unknown_ignored(self):
        self.assertNotIn("ended_at", self.end("prompt_input_exit", HERDR_AGENT_ID="general-abc123"))
        self.assertNotIn("ended_at", self.end("prompt_input_exit", HERDR_AGENTS="off"))
        self.assertNotIn("ended_at", self.end("prompt_input_exit", sid="other"))


class SessionStartUnitTest(unittest.TestCase):
    def test_claude_args(self):
        import sys
        from _base import LIB
        sys.path.insert(0, str(LIB))
        from herdragent.hooks import session_start
        self.assertEqual(session_start.claude_args(["claude", "--model", "x"]), ["--model", "x"])
        self.assertEqual(session_start.claude_args(["/usr/local/bin/node", "/x/claude", "-c"]), ["-c"])
        self.assertIsNone(session_start.claude_args(["zsh"]))
        self.assertIsNone(session_start.claude_args([]))
        self.assertEqual(session_start.export_line("/a b/herdr-agent"), "export HERDR_AGENT='/a b/herdr-agent'\n")


class SessionStartKindTest(IsolatedTestCase):
    ADIR = "/r/.agent-session/s1/task"

    def kind_env(self, kind, **extra):
        env = self.herdr_env(HERDR_AGENTS_RECORD="off", HERDR_AGENT_DEPTH="1", HERDR_AGENT_KIND=kind,
                             HERDR_AGENT_ID=f"{kind}-abc123", HERDR_ARTIFACTS_DIR=self.ADIR)
        env.update(extra)
        return env

    def start(self, env, source="startup", **payload):
        r = self.run_hook("session-start", dict({"session_id": "s2", "source": source, "cwd": str(self.root)},
                                                **payload), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.json()["hookSpecificOutput"]["additionalContext"] if r.stdout else None

    def test_orchestrators_get_kind_context(self):
        from herdragent import policy
        for kind in policy.ORCHESTRATOR_KINDS:
            with self.subTest(kind):
                text = self.start(self.kind_env(kind), agent_type=f"herdr-agents:{kind}-orchestrator")
                self.assertIn(f"# herdr-agents: {kind} orchestrator", text)
                self.assertIn(self.ADIR, text)
                self.assertIn(str(CLI), text)
                self.assertIn(" done --status <" + "|".join(policy.done_statuses(kind)) + ">", text)
                self.assertIn(", ".join(policy.allowed_children(kind)), text)
                self.assertNotIn("# Herdr sub-agents", text)
                self.assertNotIn("{{HERDR_AGENT}}", text)

    def test_format_named_only_for_checked_statuses(self):
        self.assertIn("TASKS-FORMAT.md", self.start(self.kind_env("planner")))
        self.assertIn("TASKS-FORMAT.md", self.start(self.kind_env("verify")))
        self.assertIn("TASKS-FORMAT.md", self.start(self.kind_env("review")))
        self.assertNotIn("TASKS-FORMAT.md", self.start(self.kind_env("design")))
        self.assertNotIn("TASKS-FORMAT.md", self.start(self.kind_env("implementer")))
        self.assertNotIn("TASKS-FORMAT.md", self.start(self.kind_env("reproducer")))
        self.assertNotIn("TASKS-FORMAT.md", self.start(self.kind_env("test-strategy")))
        self.assertNotIn("TASKS-FORMAT.md", self.start(self.kind_env("test-review")))

    def test_reproducer_context(self):
        text = self.start(self.kind_env("reproducer"), agent_type="herdr-agents:reproducer-orchestrator")
        self.assertIn(" done --status <reproduced|not_reproduced|cannot_reproduce>", text)
        self.assertIn("You may launch only these kinds: readonly, vault, verifier.", text)
        self.assertIn("Write guard: Edit and Write work only inside the artifacts directory", text)

    def test_test_strategy_context(self):
        text = self.start(self.kind_env("test-strategy"), agent_type="herdr-agents:test-strategy-orchestrator")
        self.assertIn(" done --status <proposed|not_needed>", text)
        self.assertIn("You may launch only these kinds: readonly, vault.", text)
        self.assertIn("Write guard: Edit and Write work only inside the artifacts directory", text)

    def test_test_review_context(self):
        text = self.start(self.kind_env("test-review"), agent_type="herdr-agents:test-review-orchestrator")
        self.assertIn(" done --status <passed|issues_found>", text)
        self.assertIn("You may launch only these kinds: readonly, vault.", text)
        self.assertIn("Write guard: Edit and Write work only inside the artifacts directory", text)

    def test_review_context(self):
        text = self.start(self.kind_env("review"), agent_type="herdr-agents:review-orchestrator")
        self.assertIn("# herdr-agents: review orchestrator", text)
        self.assertIn(" done --status <approved|fixes_needed|needs_plan|cancelled>", text)
        self.assertIn("You may launch only these kinds: readonly, vault.", text)
        self.assertIn("Write guard: Edit and Write work only inside the artifacts directory", text)
        self.assertIn("TASKS-FORMAT.md", text)

    def test_orchestrator_off_still_injects_kind_context(self):
        self.assertIsNotNone(self.start(self.kind_env("planner", CLAUDE_ORCHESTRATOR="off")))

    def test_sources(self):
        for source in ("clear", "compact"):
            self.assertIsNotNone(self.start(self.kind_env("planner"), source=source))
        self.assertIsNone(self.start(self.kind_env("planner"), source="resume"))

    def test_not_injected(self):
        cases = {
            "leaf kinds": [self.kind_env(k) for k in ("readonly", "writer", "worker", "vault", "verifier", "legacy")],
            "unknown kind": [self.kind_env("bogus")],
            "outside herdr": [dict(self.kind_env("planner"), HERDR_ENV="")],
            "no agent id": [dict(self.kind_env("planner"), HERDR_AGENT_ID="")],
            "sdk": [self.kind_env("planner", CLAUDE_CODE_ENTRYPOINT="sdk-py")],
            "master off": [self.kind_env("planner", HERDR_AGENTS="off")],
        }
        for name, envs in cases.items():
            for env in envs:
                with self.subTest(name, kind=env["HERDR_AGENT_KIND"]):
                    self.assertIsNone(self.start(env))
        self.assertIsNone(self.start(self.kind_env("planner"), agent_id="a1"))

    def test_missing_artifacts_dir_is_explained(self):
        env = self.kind_env("planner")
        del env["HERDR_ARTIFACTS_DIR"]
        self.assertIn("HERDR_ARTIFACTS_DIR is missing", self.start(env))



class SessionStartAutonomyTest(IsolatedTestCase):
    ROOT = "root-sid-1"
    ADIR = "/tmp/herdr-artifacts"

    def setUp(self):
        super().setUp()
        self.wt_state = self.root / "wt-state"

    def write_state(self, mode, status="active", sid=None):
        path = self.wt_state / "sessions" / f"{sid or self.ROOT}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"version": 1, "root_session_id": sid or self.ROOT, "status": status, "mode": "lazy", "repos": []}
        if mode is not None:
            data["autonomy"] = mode
        path.write_text(json.dumps(data), encoding="utf-8")

    def main_env(self, **extra):
        return self.herdr_env(HERDR_AGENTS_RECORD="off", AGENT_WORKTREE_STATE_DIR=str(self.wt_state), **extra)

    def kind_env(self, kind, **extra):
        return self.main_env(HERDR_AGENT_DEPTH="1", HERDR_AGENT_KIND=kind, HERDR_AGENT_ID=f"{kind}-abc123",
                             HERDR_ARTIFACTS_DIR=self.ADIR, HERDR_ROOT_SESSION_ID=self.ROOT, **extra)

    def start(self, env, sid):
        r = self.run_hook("session-start", {"session_id": sid, "source": "startup", "cwd": str(self.root)}, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.json()["hookSpecificOutput"]["additionalContext"]

    def test_interactive_and_no_state_unchanged(self):
        base_main = self.start(self.main_env(), self.ROOT)
        base_kind = self.start(self.kind_env("implementer"), "child-own")
        self.assertNotIn("Task autonomy", base_main + base_kind)
        for mode, status in (("interactive", "active"), (None, "active"), ("turbo", "active"), ("auto", "finished")):
            with self.subTest(mode=mode, status=status):
                self.write_state(mode, status)
                self.assertEqual(self.start(self.main_env(), self.ROOT), base_main)
                self.assertEqual(self.start(self.kind_env("implementer"), "child-own"), base_kind)

    def test_main_gets_block_from_payload_session(self):
        for mode in ("auto", "full-auto"):
            with self.subTest(mode=mode):
                self.write_state(mode)
                text = self.start(self.main_env(CLAUDE_CODE_SESSION_ID="other"), self.ROOT)
                self.assertIn(f"Task autonomy ({mode})", text)
                self.assertIn("Triage → Planner → Implementer → Verify", text)
                self.assertNotIn("Task autonomy", self.start(self.main_env(), "other-session"))

    def test_main_falls_back_to_claude_code_session_id(self):
        self.write_state("auto")
        r = self.run_hook("session-start", {"source": "startup"}, env=self.main_env(CLAUDE_CODE_SESSION_ID=self.ROOT))
        self.assertIn("Task autonomy (auto)", r.json()["hookSpecificOutput"]["additionalContext"])

    def test_orchestrator_gets_kind_block_from_root(self):
        self.write_state("full-auto")
        text = self.start(self.kind_env("planner"), "child-own")
        self.assertIn("# herdr-agents: planner orchestrator", text)
        self.assertIn("Task autonomy (full-auto)", text)
        self.assertIn("Approved by: planner (full-auto)", text)
        text = self.start(self.kind_env("implementer"), "child-own")
        self.assertIn("Never call AskUserQuestion", text)
        no_root = self.kind_env("planner")
        no_root.pop("HERDR_ROOT_SESSION_ID")
        self.assertNotIn("Task autonomy", self.start(no_root, "child-own"))

class SessionStartResumeChildrenTest(IsolatedTestCase):
    ROOT = "root-sid-1"

    def add_agent(self, aid, role="explore", status="working", parent=None, root=None, **extra):
        d = self.agent_root / aid
        d.mkdir(parents=True, exist_ok=True)
        meta = {"id": aid, "role": role, "status": status, "parent_agent_id": parent,
                "root_session_id": root or self.ROOT}
        meta.update(extra)
        (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    def resume(self, env, sid=None, source="resume", **payload):
        data = {"session_id": sid or self.ROOT, "source": source, "cwd": str(self.root)}
        data.update(payload)
        r = self.run_hook("session-start", data, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def main_env(self, **extra):
        return self.herdr_env(HERDR_AGENTS_RECORD="off", **extra)

    def spawn_env(self, aid="planner-abc123", **extra):
        return self.main_env(HERDR_AGENT_DEPTH="1", HERDR_AGENT_ID=aid, HERDR_ROOT_SESSION_ID=self.ROOT, **extra)

    def context(self, out):
        hso = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "SessionStart")
        return hso["additionalContext"]

    def test_main_lists_live_direct_children(self):
        self.add_agent("explore-aaa111", "explore", "working")
        self.add_agent("planner-bbb222", "planner", "blocked")
        self.add_agent("nested-ccc333", "explore", "working", parent="planner-bbb222")
        self.add_agent("other-ddd444", "explore", "working", root="another-root")
        text = self.context(self.resume(self.main_env()))
        self.assertEqual(
            text,
            "Live sub-agents of this session (their background waits ended with the previous process): "
            "explore-aaa111 (explore, working), planner-bbb222 (planner, blocked); "
            f'run "{CLI} wait <id> --close" in the background to collect each result.')

    def test_spawn_lists_own_children_only(self):
        self.add_agent("planner-abc123", "planner", "working")
        self.add_agent("explore-eee555", "explore", "working", parent="planner-abc123")
        self.add_agent("explore-fff666", "explore", "working", parent="someone-else")
        self.add_agent("explore-ggg777", "explore", "working")
        text = self.context(self.resume(self.spawn_env(), sid="spawn-own-sid"))
        self.assertIn("explore-eee555 (explore, working)", text)
        for other in ("explore-fff666", "explore-ggg777", "planner-abc123 ("):
            self.assertNotIn(other, text)

    def test_finished_children_are_not_shown(self):
        for i, status in enumerate(("done", "dead", "error", "closed", "no_result")):
            self.add_agent(f"explore-fin{i}", "explore", status)
        self.add_agent("explore-shut1", "explore", "working", closed=True)
        self.assertEqual(self.resume(self.main_env()), "")
        self.add_agent("explore-live1", "explore", "timeout")
        text = self.context(self.resume(self.main_env()))
        self.assertIn("explore-live1 (explore, timeout)", text)
        self.assertNotIn("explore-fin", text)
        self.assertNotIn("explore-shut1", text)

    def test_resume_without_children_prints_nothing(self):
        self.add_agent("explore-other1", "explore", "working", root="another-root")
        for env, sid in ((self.main_env(), self.ROOT), (self.spawn_env(), "spawn-own-sid"),
                         (self.main_env(CLAUDE_ORCHESTRATOR="off"), self.ROOT)):
            self.assertEqual(self.resume(env, sid=sid), "")

    def test_other_sources_do_not_change(self):
        self.add_agent("explore-aaa111", "explore", "working")
        for source in ("startup", "clear", "compact"):
            with self.subTest(source=source):
                text = self.context(self.resume(self.main_env(), source=source))
                self.assertIn("# Herdr sub-agents", text)
                self.assertNotIn("Live sub-agents of this session", text)

    def test_not_for_subagents_sdk_or_outside_herdr(self):
        self.add_agent("explore-aaa111", "explore", "working")
        self.assertEqual(self.resume(self.main_env(), agent_id="a1"), "")
        self.assertEqual(self.resume(self.main_env(), agent_type="Explore"), "")
        self.assertEqual(self.resume(self.main_env(CLAUDE_CODE_ENTRYPOINT="sdk-py")), "")
        self.assertEqual(self.resume(self.make_env(HERDR_AGENTS_RECORD="off")), "")
        self.assertEqual(self.resume(self.main_env(HERDR_AGENTS="off")), "")


class SessionEndCascadeTest(unittest.TestCase):
    def setUp(self):
        from unittest import mock
        from herdragent import waiting
        from herdragent.hooks import session_end
        self.session_end = session_end
        self.close_tree = mock.Mock()
        patcher = mock.patch.object(waiting, "close_tree", self.close_tree, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_agent_exit_closes_tree(self):
        for reason in ("prompt_input_exit", "logout"):
            with self.subTest(reason):
                self.close_tree.reset_mock()
                self.assertTrue(self.session_end.cascade({"reason": reason}, {"HERDR_AGENT_ID": "planner-abc123"}))
                self.close_tree.assert_called_once_with("planner-abc123", force=True)

    def test_no_cascade(self):
        cases = [
            ({"reason": "other"}, {"HERDR_AGENT_ID": "planner-abc123"}),
            ({"reason": "clear"}, {"HERDR_AGENT_ID": "planner-abc123"}),
            ({"reason": "prompt_input_exit"}, {}),
            ({"reason": "prompt_input_exit"}, {"HERDR_AGENT_ID": "../x"}),
            ({"reason": "prompt_input_exit"}, {"HERDR_AGENT_ID": "a", "CLAUDE_CODE_ENTRYPOINT": "sdk-ts"}),
        ]
        for payload, env in cases:
            with self.subTest(payload=payload, env=env):
                self.assertFalse(self.session_end.cascade(payload, env))
        self.close_tree.assert_not_called()

    def test_failure_is_swallowed(self):
        import io
        from unittest import mock
        self.close_tree.side_effect = RuntimeError("boom")
        stdin = io.StringIO(json.dumps({"session_id": "s1", "reason": "prompt_input_exit"}))
        with mock.patch.dict(os.environ, {"HERDR_AGENT_ID": "planner-abc123"}), \
                mock.patch("sys.stdin", stdin), mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(self.session_end.main([]), 0)
        self.close_tree.assert_called_once()


if __name__ == "__main__":
    unittest.main()
