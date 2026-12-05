import sys
import unittest

from _base import LIB, IsolatedTestCase

sys.path.insert(0, str(LIB))

from herdragent import roles  # noqa: E402

RO = "Edit,Write,NotebookEdit,Agent,Task,EnterPlanMode,ExitPlanMode"
WORKER_RO = "Edit,Write,NotebookEdit"
ORCH_RO = "Edit,NotebookEdit"


def build(role="worker", **kw):
    base = dict(settings_path="/s.json", session_id="sid", name=f"{roles.sanitize_role(role)}-abc123", role=role,
                model="sonnet", effort="medium", cli_path="/opt/x y/herdr-agent")
    base.update(kw)
    return roles.build_claude_args(**base)


def flag_values(args, flag):
    return [args[i + 1] for i, a in enumerate(args) if a == flag]


class RolesTest(unittest.TestCase):
    def test_default_role(self):
        args = build()
        self.assertEqual(args[:6], ["--settings", "/s.json", "--session-id", "sid", "--name", "worker-abc123"])
        self.assertEqual(flag_values(args, "--permission-mode"), ["auto"])
        self.assertNotIn("--disallowedTools", args)
        self.assertNotIn("--agent", args)
        prompt = flag_values(args, "--append-system-prompt")[0]
        self.assertEqual(prompt, roles.SYSTEM_PROMPT)

    def test_explore_is_read_only(self):
        args = build("explore")
        self.assertEqual(flag_values(args, "--disallowedTools"), [RO])
        self.assertEqual(flag_values(args, "--permission-mode"), ["auto"])
        prompt = flag_values(args, "--append-system-prompt")[0]
        self.assertIn(roles.READONLY_PROMPT, prompt)
        self.assertNotIn(roles.PLAN_PROMPT, prompt)

    def test_plan_is_read_only_with_plan_prompt(self):
        args = build("Plan")
        self.assertEqual(flag_values(args, "--disallowedTools"), [RO])
        prompt = flag_values(args, "--append-system-prompt")[0]
        self.assertIn(roles.READONLY_PROMPT, prompt)
        self.assertIn(roles.PLAN_PROMPT, prompt)
        self.assertNotIn("plan", flag_values(args, "--permission-mode"))
        self.assertIn("Guardrails CLI:", prompt)
        self.assertNotIn("`vault", prompt)
        self.assertIn("never as a silent deviation", prompt)

    def test_guardrails_instruction_only_in_plan_role(self):
        for role in ("worker", "explore"):
            self.assertNotIn("guardrails", flag_values(build(role), "--append-system-prompt")[0])

    def test_read_only_flag_on_any_role(self):
        args = build("reviewer", read_only=True)
        self.assertEqual(flag_values(args, "--disallowedTools"), [RO])
        self.assertIn(roles.READONLY_PROMPT, flag_values(args, "--append-system-prompt")[0])

    def test_agent_flag(self):
        args = build("code-reviewer", agent="code-reviewer")
        self.assertEqual(flag_values(args, "--agent"), ["code-reviewer"])

    def test_user_permission_mode_wins(self):
        for user in (["--permission-mode", "plan"], ["--permission-mode=default"], ["--dangerously-skip-permissions"]):
            args = build("explore", user_args=user)
            self.assertEqual(args[-len(user):], user)
            self.assertEqual(args.count("--permission-mode") + sum(a.startswith("--permission-mode=") for a in args),
                             1 if "--dangerously-skip-permissions" not in user else 0)

    def test_empty_permission_mode(self):
        self.assertNotIn("--permission-mode", build(permission_mode=""))

    def test_disallowed_merge(self):
        args = build("explore", user_args=["--disallowedTools", "Bash(git push:*)", "WebFetch", "--model", "x"])
        self.assertEqual(flag_values(args, "--disallowedTools"), [RO + ",Bash(git push:*),WebFetch"])
        self.assertEqual(args[-2:], ["--model", "x"])
        args = build("plan", user_args=["--disallowed-tools=Edit,Bash(rm a,b)"])
        self.assertEqual(flag_values(args, "--disallowedTools"), [RO + ",Bash(rm a,b)"])
        self.assertNotIn("--disallowed-tools=Edit,Bash(rm a,b)", args)

    def test_read_only_kept_against_user_overrides(self):
        args = build("explore", user_args=["--allowedTools", "Edit", "--disallowedTools", ""])
        self.assertEqual(flag_values(args, "--disallowedTools"), [RO])
        self.assertEqual(args[-2:], ["--allowedTools", "Edit"])

    def test_disallowed_untouched_without_preset(self):
        user = ["--disallowedTools", "Bash", "WebFetch"]
        self.assertEqual(build(user_args=user)[-3:], user)

    def test_delegate_prompt_embeds_cli_path(self):
        prompt = flag_values(build("plan", delegate=True), "--append-system-prompt")[0]
        self.assertIn("`'/opt/x y/herdr-agent' run <role>`", prompt)
        self.assertIn("herdr-agent skill", prompt)
        self.assertNotIn("`orchestrator` skill", prompt)
        self.assertIn("Agent", flag_values(build("plan", delegate=True), "--disallowedTools")[0])

    def test_no_system_prompt(self):
        self.assertNotIn("--append-system-prompt", build("explore", no_system_prompt=True))

    def test_sanitize_role(self):
        self.assertEqual(roles.sanitize_role("Code Reviewer!"), "code-reviewer")
        self.assertEqual(roles.sanitize_role("123"), "agent")
        self.assertEqual(roles.sanitize_role("plugin:my-agent"), "plugin-my-agent")


class KindRolesTest(unittest.TestCase):
    def prompt(self, args):
        return flag_values(args, "--append-system-prompt")[0]

    def test_worker_cannot_write(self):
        args = build("general", kind="worker", env={})
        self.assertEqual(flag_values(args, "--disallowedTools"), [WORKER_RO])
        self.assertEqual(self.prompt(args), roles.SYSTEM_PROMPT)

    def test_inferred_worker_keeps_edit_tools(self):
        args = build("general", kind="worker", env={}, kind_inferred=True)
        self.assertNotIn("--disallowedTools", args)
        self.assertEqual(roles.disallowed_for("general", kind="worker", env={}, kind_inferred=True), ())
        self.assertEqual(roles.disallowed_for("explore", kind="readonly", env={}, kind_inferred=True),
                         roles.READONLY_DISALLOWED)

    def test_no_multiedit_in_presets(self):
        for preset in (roles.READONLY_DISALLOWED, roles.WORKER_DISALLOWED, roles.ORCHESTRATOR_DISALLOWED):
            self.assertNotIn("MultiEdit", preset)

    def test_worker_legacy_policy_escape(self):
        args = build("general", kind="worker", env={"HERDR_AGENTS_POLICY": "legacy"})
        self.assertNotIn("--disallowedTools", args)

    def test_worker_merges_user_disallowed(self):
        args = build("general", kind="worker", env={}, user_args=["--disallowedTools", "WebFetch"])
        self.assertEqual(flag_values(args, "--disallowedTools"), [WORKER_RO + ",WebFetch"])

    def test_writer_unrestricted_with_writer_prompt(self):
        args = build("general", kind="writer")
        self.assertNotIn("--disallowedTools", args)
        prompt = self.prompt(args)
        self.assertIn(roles.WRITER_PROMPT, prompt)
        self.assertIn("Do not leave comments in code", prompt)
        self.assertIn("Do not delegate", prompt)

    def test_readonly_kind(self):
        args = build("general", kind="readonly")
        self.assertEqual(flag_values(args, "--disallowedTools"), [RO])
        self.assertIn(roles.READONLY_PROMPT, self.prompt(args))

    def test_kind_overrides_role_based_read_only(self):
        args = build("plan", kind="planner", interactive=True)
        self.assertEqual(flag_values(args, "--disallowedTools"), [ORCH_RO])
        prompt = self.prompt(args)
        self.assertNotIn(roles.READONLY_PROMPT, prompt)
        self.assertNotIn(roles.PLAN_PROMPT, prompt)
        self.assertIn(roles.PLAN_PROMPT, self.prompt(build("plan", kind="readonly")))

    def test_vault_verifier_legacy_unrestricted(self):
        for kind in ("vault", "verifier", "legacy"):
            self.assertNotIn("--disallowedTools", build("x", kind=kind), kind)

    def test_orchestrator_prompt(self):
        args = build(agent="herdr-agents:planner-orchestrator", role="planner-orchestrator", kind="planner",
                     interactive=True)
        self.assertEqual(flag_values(args, "--disallowedTools"), [ORCH_RO])
        prompt = self.prompt(args)
        self.assertNotIn(roles.SYSTEM_PROMPT, prompt)
        self.assertIn("`'/opt/x y/herdr-agent' done --status <STATUS> --result-file <ABSOLUTE_PATH>", prompt)
        self.assertIn("allowed statuses: approved, rejected, cancelled.", prompt)
        self.assertIn("Kinds you may launch: research, design, critic, test-strategy, reproducer, vault, readonly;",
                      prompt)
        self.assertIn("`'/opt/x y/herdr-agent' run <role> --kind <kind>", prompt)
        self.assertIn("$HERDR_ARTIFACTS_DIR", prompt)
        self.assertNotIn(roles.DELEGATE_TEMPLATE[:40], prompt)

    def test_orchestrator_prompt_ignores_legacy_delegate(self):
        prompt = self.prompt(build("x", kind="implementer", interactive=True, delegate=True))
        self.assertIn("Kinds you may launch: writer, reproducer, test-review;", prompt)
        self.assertNotIn("read-only subtasks", prompt)

    def test_review_prompt(self):
        args = build(agent="herdr-agents:review-orchestrator", role="review", kind="review", interactive=True)
        self.assertEqual(flag_values(args, "--disallowedTools"), [ORCH_RO])
        prompt = self.prompt(args)
        self.assertIn("allowed statuses: approved, fixes_needed, needs_plan, cancelled.", prompt)
        self.assertIn("Kinds you may launch: readonly, vault;", prompt)

    def test_interactive_non_orchestrator(self):
        prompt = self.prompt(build("general", kind="worker", interactive=True, env={}))
        self.assertIn("allowed statuses: done.", prompt)
        self.assertNotIn("Kinds you may launch", prompt)

    def test_every_orchestrator_lists_its_kinds_and_statuses(self):
        from herdragent import policy
        for kind in policy.ORCHESTRATOR_KINDS:
            prompt = self.prompt(build("x", kind=kind, interactive=True))
            self.assertIn("allowed statuses: " + ", ".join(policy.DONE_STATUSES[kind]) + ".", prompt)
            self.assertIn("Kinds you may launch: " + ", ".join(policy.ALLOWED[kind]) + ";", prompt)

    def test_no_kind_keeps_legacy_behaviour(self):
        self.assertNotIn("--disallowedTools", build("general"))
        self.assertEqual(flag_values(build("explore"), "--disallowedTools"), [RO])


class RolesCliTest(IsolatedTestCase):
    def argv_of_started_agent(self, *args):
        r = self.run_cli("spawn", "--prompt", "hi", *args, env=self.herdr_env())
        self.assertEqual(r.returncode, 0, r.stderr)
        aid = r.stdout.strip()
        pane = next(p for p in self.fake_panes().values() if p.get("agent_name") == aid)
        return aid, pane["process_argv"]

    def test_explore_argv(self):
        aid, argv = self.argv_of_started_agent("explore", "--", "--disallowedTools", "WebFetch")
        self.assertTrue(aid.startswith("explore-"))
        self.assertEqual(flag_values(argv, "--disallowedTools"), [RO + ",WebFetch"])

    def test_agent_defaults_role(self):
        aid, argv = self.argv_of_started_agent("--agent", "Code Reviewer", "--read-only")
        self.assertTrue(aid.startswith("code-reviewer-"))
        self.assertEqual(flag_values(argv, "--agent"), ["Code Reviewer"])
        self.assertEqual(flag_values(argv, "--disallowedTools"), [RO])

    def test_abbreviated_options_rejected(self):
        r = self.run_cli("spawn", "--prompt", "hi", "--mod", "explore", "general", env=self.herdr_env())
        self.assertEqual(r.returncode, 2)
        self.assertIn("unrecognized arguments", r.stderr)
        self.assertEqual(self.fake_calls(mutating=True), [])

    def test_role_or_agent_required(self):
        r = self.run_cli("spawn", "--prompt", "hi", env=self.herdr_env())
        self.assertEqual(r.returncode, 2)
        self.assertIn("role is required", r.stderr)


if __name__ == "__main__":
    unittest.main()
