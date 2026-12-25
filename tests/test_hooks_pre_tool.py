import json
import os
import shlex
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from _base import CLI, LIB, IsolatedTestCase, Result


class PreAgentCase(IsolatedTestCase):
    def agent(self, subagent_type="Explore", env=None, mode=None, **tool_input):
        payload = {"session_id": "s1", "tool_name": "Agent", "tool_use_id": "toolu_01ABC",
                   "tool_input": dict({"prompt": "find the parser", "description": "d"}, **tool_input)}
        if mode:
            payload["permission_mode"] = mode
        if subagent_type is not None:
            payload["tool_input"]["subagent_type"] = subagent_type
        r = self.run_hook("pre-agent", payload, env=env if env is not None else self.herdr_env())
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def denied(self, r):
        out = r.json()["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "PreToolUse")
        self.assertEqual(out["permissionDecision"], "deny")
        return out["permissionDecisionReason"]

    def command_of(self, reason):
        start = reason.index("parallel work): ") + len("parallel work): ")
        end = reason.index(". The explore/plan roles")
        return shlex.split(reason[start:end])


class PreAgentTest(PreAgentCase):
    def test_explore_denied_in_herdr(self):
        reason = self.denied(self.agent("Explore"))
        argv = self.command_of(reason)
        self.assertEqual(argv[0], str(CLI))
        self.assertEqual(argv[1:5], ["run", "explore", "--model", "haiku"])
        prompt_file = Path(argv[argv.index("--prompt-file") + 1])
        self.assertEqual(prompt_file.parent, self.state_dir / "prompts")
        self.assertEqual(prompt_file.read_text(), "find the parser")
        self.assertIn("plan mode", reason)
        self.assertIn("read-only", reason)

    def test_vault_keeper_search_read_only_only_in_plan_mode(self):
        prompt = "Operation: search\nQuestion: x"
        argv = self.command_of(self.denied(self.agent("vault-keeper", prompt=prompt, mode="plan")))
        self.assertEqual(argv[1:5], ["run", "vault-keeper", "--agent", "vault-keeper"])
        self.assertIn("--read-only", argv)
        for mode in (None, "default", "auto"):
            with self.subTest(mode):
                argv = self.command_of(self.denied(self.agent("vault-keeper", prompt=prompt, mode=mode)))
                self.assertNotIn("--read-only", argv)

    def test_plugin_namespaced_agents_use_bare_role(self):
        prompt = "Operation: search\nQuestion: x"
        argv = self.command_of(self.denied(
            self.agent("agent-vault:vault-keeper", prompt=prompt, mode="plan")))
        self.assertEqual(argv[1:5], ["run", "vault-keeper", "--agent", "agent-vault:vault-keeper"])
        self.assertIn("--read-only", argv)
        argv = self.command_of(self.denied(self.agent("agent-vault:vault-keeper", prompt=prompt)))
        self.assertNotIn("--read-only", argv)
        argv = self.command_of(self.denied(self.agent("verify-loop:verify-reviewer")))
        self.assertEqual(argv[1:5], ["run", "verify-reviewer", "--agent", "verify-loop:verify-reviewer"])

    def test_vault_reviewer_always_read_only(self):
        for name in ("vault-reviewer", "agent-vault:vault-reviewer"):
            for mode in (None, "default", "plan"):
                with self.subTest(name=name, mode=mode):
                    argv = self.command_of(self.denied(self.agent(name, prompt="review", mode=mode)))
                    self.assertEqual(argv[1:5], ["run", "vault-reviewer", "--agent", name])
                    self.assertIn("--read-only", argv)

    def test_vault_keeper_other_operations_not_read_only(self):
        for prompt in ("Operation: remember\nnote", "Operation: update", "do something"):
            with self.subTest(prompt):
                argv = self.command_of(self.denied(self.agent("vault-keeper", prompt=prompt)))
                self.assertNotIn("--read-only", argv)

    def test_plan_delegates_below_max_depth(self):
        argv = self.command_of(self.denied(self.agent("Plan")))
        self.assertEqual(argv[1:4], ["run", "plan", "--delegate"])
        self.assertEqual(argv[argv.index("--model") + 1], "opus")
        env = self.herdr_env(HERDR_AGENT_DEPTH="1", HERDR_AGENT_MAY_DELEGATE="1")
        argv = self.command_of(self.denied(self.agent("Plan", env=env)))
        self.assertEqual(argv[1:3], ["run", "plan"])
        self.assertNotIn("--delegate", argv)

    def test_general_and_custom_types(self):
        for t in ("general-purpose", None):
            argv = self.command_of(self.denied(self.agent(t)))
            self.assertEqual(argv[1:3], ["run", "general"])
            self.assertNotIn("--model", argv)
        argv = self.command_of(self.denied(self.agent("Code Reviewer")))
        self.assertEqual(argv[1:5], ["run", "code-reviewer", "--agent", "Code Reviewer"])

    def test_model_and_effort_mapped(self):
        argv = self.command_of(self.denied(self.agent("general-purpose", model="sonnet", effort="HIGH")))
        self.assertEqual(argv[argv.index("--model") + 1], "sonnet")
        self.assertEqual(argv[argv.index("--effort") + 1], "high")
        argv = self.command_of(self.denied(self.agent("Explore", model="opus", effort="bogus")))
        self.assertEqual(argv[argv.index("--model") + 1], "opus")
        self.assertNotIn("--effort", argv)

    def test_prompt_file_name_sanitized(self):
        payload = {"tool_use_id": "../../etc/x", "tool_input": {"subagent_type": "Explore", "prompt": "p"}}
        r = self.run_hook("pre-agent", payload, env=self.herdr_env())
        argv = self.command_of(self.denied(r))
        prompt_file = Path(argv[argv.index("--prompt-file") + 1])
        self.assertEqual(prompt_file.parent, self.state_dir / "prompts")

    def test_old_prompt_files_pruned(self):
        d = self.state_dir / "prompts"
        d.mkdir(parents=True)
        old, recent, other = d / "toolu_old.md", d / "toolu_recent.md", d / "keep.txt"
        for f in (old, recent, other):
            f.write_text("x")
        stale = time.time() - 8 * 24 * 3600
        os.utime(old, (stale, stale))
        os.utime(other, (stale, stale))
        self.denied(self.agent("Explore"))
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(other.exists())
        self.assertTrue((d / "toolu_01ABC.md").exists())

    def test_allowed_cases(self):
        cases = {
            "outside herdr": self.make_env(),
            "no workspace": dict(self.herdr_env(), HERDR_WORKSPACE_ID=""),
            "redirect off": self.herdr_env(HERDR_AGENTS_REDIRECT="off"),
            "master off": self.herdr_env(HERDR_AGENTS="off"),
            "sdk": self.herdr_env(CLAUDE_CODE_ENTRYPOINT="sdk-cli"),
            "depth 1 no delegate": self.herdr_env(HERDR_AGENT_DEPTH="1"),
        }
        for name, env in cases.items():
            with self.subTest(name):
                self.assertEqual(self.agent("Explore", env=env).stdout, "")
        self.assertFalse((self.state_dir / "prompts").exists())

    def test_passthrough(self):
        for t in ("claude-code-guide", "statusline-setup"):
            self.assertEqual(self.agent(t).stdout, "")
        env = self.herdr_env(HERDR_AGENTS_PASSTHROUGH="Explore")
        self.assertEqual(self.agent("Explore", env=env).stdout, "")
        self.denied(self.agent("claude-code-guide", env=env))

    def test_depth_1_with_delegate_denied(self):
        env = self.herdr_env(HERDR_AGENT_DEPTH="1", HERDR_AGENT_MAY_DELEGATE="1")
        self.denied(self.agent("Explore", env=env))

    def test_garbage_fail_open(self):
        for data in ("nope", "[]", json.dumps({"tool_input": "x"})):
            r = self.run_hook("pre-agent", data, env=self.herdr_env())
            self.assertEqual((r.returncode, r.stdout), (0, ""))


class PreBashCase(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.bindir = self.home / ".local" / "bin"
        self.bindir.mkdir(parents=True)
        self.link = self.bindir / "herdr-agent"
        self.link.symlink_to(CLI)
        self.foreign = self.bindir / "other" / "herdr-agent"
        self.foreign.parent.mkdir()
        self.foreign.write_text("#!/bin/sh\n")
        self.foreign.chmod(0o755)

    def bash(self, command, mode="default", env=None):
        payload = {"session_id": "s1", "tool_name": "Bash", "permission_mode": mode, "cwd": str(self.root / "repo"),
                   "tool_input": {"command": command, "description": "x"}}
        r = self.run_hook("pre-bash", payload, env=env if env is not None else self.herdr_env())
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def assert_allowed(self, command, **kw):
        r = self.bash(command, **kw)
        self.assertTrue(r.stdout, f"not allowed: {command!r}")
        out = r.json()["hookSpecificOutput"]
        self.assertEqual(out, {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                               "permissionDecisionReason": "herdr-agent (herdr-agents plugin)"})

    def assert_silent(self, command, **kw):
        self.assertEqual(self.bash(command, **kw).stdout, "", f"allowed: {command!r}")

    def assert_denied(self, command, **kw):
        r = self.bash(command, **kw)
        self.assertTrue(r.stdout, f"not denied: {command!r}")
        return self.guard_reason(r)

    def guard_reason(self, r):
        out = r.json()["hookSpecificOutput"]
        self.assertEqual(set(out), {"hookEventName", "permissionDecision", "permissionDecisionReason"})
        self.assertEqual(out["hookEventName"], "PreToolUse")
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertRegex(out["permissionDecisionReason"], r"^Orchestrator Bash guard \([a-z-]+\): ")
        return out["permissionDecisionReason"]


class PreBashTest(PreBashCase):
    def test_allowed_forms(self):
        cli = shlex.quote(str(CLI))
        for command in (
            f"{cli} run explore --model haiku --prompt-file /tmp/p.md",
            f"'{CLI}' status general-abc123",
            f"{cli} wait reviewer-1a2b3c --timeout 600",
            "~/.local/bin/herdr-agent list --json",
            f"{self.link} gc --dry-run",
            "\"$HERDR_AGENT\" run general -f \"$TMPDIR/p.md\"",
            "${HERDR_AGENT} path",
            f"{cli} send x -p 'a; b | c && $(d) `e` > f'",
            f"{cli} run general \\\n  --prompt-file /tmp/p.md",
        ):
            with self.subTest(command):
                self.assert_allowed(command)

    def test_render_is_never_auto_allowed(self):
        cli = shlex.quote(str(CLI))
        for command in (f"{cli} render x.md", '"$HERDR_AGENT" render /tmp/x.md', f"{cli} render --title T x.md"):
            with self.subTest(command):
                self.assert_silent(command)

    def test_gc_artifacts_needs_a_prompt(self):
        cli = shlex.quote(str(CLI))
        self.assert_allowed(f"{cli} gc")
        self.assert_allowed(f"{cli} gc --orphans --close-idle --older-than 2")
        self.assert_allowed(f"{cli} gc --artifacts --dry-run")
        for command in (f"{cli} gc --artifacts", f"{cli} gc --older-than 1 --artifacts --cwd /tmp/r",
                        f"{cli} gc --artifacts -- --dry-run", f"{cli} gc --bogus"):
            with self.subTest(command):
                self.assert_silent(command)

    def test_bare_name_via_path(self):
        env = self.herdr_env()
        env["PATH"] = f"{self.bindir}:{env['PATH']}"
        self.assert_allowed("herdr-agent version --json", env=env)
        self.assert_silent("herdr-agent version --json")

    def test_rejected(self):
        cli = shlex.quote(str(CLI))
        for command in (
            f"{self.foreign} run general -p x",
            "/usr/bin/herdr-agent run general -p x",
            f"{cli} keys general-abc123 enter",
            f"{cli} setup",
            f"{cli} hook stop",
            f"{cli}",
            f"{cli} status x; rm -rf /tmp/y",
            f"{cli} status x && echo hi",
            f"{cli} status x | cat",
            f"{cli} status x & sleep 1",
            f"{cli} run general -p \"$(cat /etc/passwd)\"",
            f"{cli} run general -p `id`",
            f"{cli} run general -p \"`id`\"",
            f"{cli} status x > /tmp/out",
            f"{cli} status x 2>&1",
            f"{cli} run general -f <(echo x)",
            f"{cli} status x\nrm -rf /tmp/y",
            f"{cli} status ${{x:-y}}",
            f"{cli} status 'unterminated",
            f"FOO=1 {cli} status x",
            f"echo {cli} status x",
            f"cd /tmp && {cli} status x",
            "$OTHER status x",
        ):
            with self.subTest(command):
                self.assert_silent(command)

    VAULT_REL = "skills/vault/bin/vault"

    def make_vault(self, base):
        path = base / self.VAULT_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)
        return path

    @property
    def VAULT(self):
        return str(self.make_vault(self.claude_dir / "plugins" / "cache" / "agent-vault" / "agent-vault" / "1.0.0"))

    def vault_payload_bash(self, command, cwd, env):
        payload = {"session_id": "s1", "tool_name": "Bash", "permission_mode": "default", "cwd": str(cwd),
                   "tool_input": {"command": command, "description": "x"}}
        r = self.run_hook("pre-bash", payload, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_vault_trusted_roots(self):
        env = self.herdr_env(HERDR_AGENT_READ_ONLY="1")
        market = self.make_vault(self.claude_dir / "plugins" / "marketplaces" / "agent-vault")
        for path in (self.VAULT, str(market)):
            with self.subTest(path):
                self.assert_allowed(f"{path} guardrails --cwd /repo", env=env)

    def test_vault_untrusted_locations(self):
        env = self.herdr_env(HERDR_AGENT_READ_ONLY="1")
        repo = self.root / "repo"
        outside = self.make_vault(self.root / "evil")
        in_repo = self.make_vault(repo)
        checkout = self.make_vault(self.home / "Desktop" / "npm-packages" / "agent-vault")
        other_plugin = self.make_vault(self.claude_dir / "plugins" / "cache" / "evil" / "agent-vault" / "1.0.0")
        escape = self.claude_dir / "plugins" / "cache" / "agent-vault" / "link" / self.VAULT_REL
        escape.parent.mkdir(parents=True)
        escape.symlink_to(outside)
        missing = self.claude_dir / "plugins" / "cache" / "agent-vault" / "gone" / self.VAULT_REL
        as_dir = self.claude_dir / "plugins" / "cache" / "agent-vault" / "dir" / self.VAULT_REL
        as_dir.mkdir(parents=True)
        for path in (outside, in_repo, checkout, other_plugin, escape, missing, as_dir):
            with self.subTest(str(path)):
                self.assertEqual(self.vault_payload_bash(f"{path} guardrails", repo, env), "")

    def test_vault_rejected_inside_cwd(self):
        env = self.herdr_env(HERDR_AGENT_READ_ONLY="1")
        repo = self.root / "repo"
        repo.mkdir()
        link = repo / "tools" / self.VAULT_REL
        link.parent.mkdir(parents=True)
        link.symlink_to(self.VAULT)
        self.assertEqual(self.vault_payload_bash(f"{link} guardrails", repo, env), "")
        self.assertTrue(self.vault_payload_bash(f"{self.VAULT} guardrails", repo, env))
        self.assertEqual(self.vault_payload_bash(f"{self.VAULT} guardrails", self.claude_dir, env), "")
        project_env = self.herdr_env(HERDR_AGENT_READ_ONLY="1", CLAUDE_PROJECT_DIR=str(self.claude_dir))
        self.assertEqual(self.vault_payload_bash(f"{self.VAULT} guardrails", repo, project_env), "")

    def test_vault_refused_without_cwd_and_project_dir(self):
        env = self.herdr_env(HERDR_AGENT_READ_ONLY="1")
        payload = {"session_id": "s1", "tool_name": "Bash", "permission_mode": "default",
                   "tool_input": {"command": f"{self.VAULT} guardrails", "description": "x"}}
        self.assertEqual(self.run_hook("pre-bash", payload, env=env).stdout, "")
        project_env = self.herdr_env(HERDR_AGENT_READ_ONLY="1", CLAUDE_PROJECT_DIR=str(self.root / "repo"))
        self.assertTrue(self.run_hook("pre-bash", payload, env=project_env).stdout)

    def test_vault_read_only_subcommands_allowed_for_read_only_roles(self):
        env = self.herdr_env(HERDR_AGENT_READ_ONLY="1")
        for sub in ("guardrails", "search", "lessons", "resolve", "covering", "status"):
            for mode in ("default", "plan"):
                with self.subTest(sub=sub, mode=mode):
                    self.assert_allowed(f"{self.VAULT} {sub} --cwd /repo --project x --vault-dir=/v", env=env, mode=mode)

    def test_vault_read_flags_allowed(self):
        env = self.herdr_env(HERDR_AGENT_READ_ONLY="1")
        for command in (
            "guardrails --cwd /repo --paths a.py b.py --format bullets --budget=5",
            "search foo --type note --code=a.py --all --limit 3 --no-stale",
            "lessons --audience qa --limit=2 --format json --proposals --no-harness",
            "covering a.py b.py --format=json --limit 4",
        ):
            with self.subTest(command=command):
                self.assert_allowed(f"{self.VAULT} {command}", env=env)

    def test_vault_writing_or_unknown_flags_not_auto_allowed(self):
        env = self.herdr_env(HERDR_AGENT_READ_ONLY="1")
        for command in (
            "resolve --create --vault-dir /tmp/evil --save user",
            "resolve --create",
            "resolve --save=user",
            "resolve --cre",
            "resolve --create=1",
            "status --create",
            "search foo --write",
            "lessons --fix",
            "guardrails --commit",
            "covering a.py --commit",
            "search foo --limit 3 --",
            "search -m x",
            "resolve --paths a.py",
        ):
            with self.subTest(command=command):
                self.assert_silent(f"{self.VAULT} {command}", env=env)

    def test_vault_not_allowed_without_read_only_role(self):
        for env in (self.herdr_env(), self.herdr_env(HERDR_AGENT_READ_ONLY="0")):
            self.assert_silent(f"{self.VAULT} guardrails --cwd /repo --paths a.py", env=env)

    def test_vault_rejected_forms(self):
        env = self.herdr_env(HERDR_AGENT_READ_ONLY="1")
        for command in (
            f"{self.VAULT} remember --cwd /repo",
            f"{self.VAULT} commit",
            f"{self.VAULT} migrate",
            f"{self.VAULT}",
            f"{self.VAULT} guardrails --cwd /repo; rm -rf /tmp/y",
            f"{self.VAULT} guardrails && echo hi",
            f"{self.VAULT} guardrails || echo hi",
            f"{self.VAULT} guardrails | cat",
            f"{self.VAULT} guardrails > /tmp/out",
            f"{self.VAULT} guardrails < /tmp/in",
            f"{self.VAULT} guardrails `id`",
            f"{self.VAULT} guardrails $(id)",
            f"cd /repo && {self.VAULT} guardrails",
            f"echo {self.VAULT} guardrails",
            "skills/vault/bin/vault guardrails",
            "/usr/bin/vault guardrails",
            f"{self.VAULT}/../../evil/skills/vault/bin/vault guardrails",
            f"{self.claude_dir}/plugins/cache/agent-vault/../agent-vault/agent-vault/1.0.0/skills/vault/bin/vault guardrails",
        ):
            with self.subTest(command):
                self.assert_silent(command, env=env)

    def test_vault_opt_out(self):
        env = self.herdr_env(HERDR_AGENT_READ_ONLY="1", HERDR_AGENTS_AUTO_ALLOW="off")
        self.assert_silent(f"{self.VAULT} guardrails --cwd /repo", env=env)

    def test_plan_mode(self):
        cli = shlex.quote(str(CLI))
        for command in (
            f"{cli} run explore --model haiku -f /tmp/p.md",
            f"{cli} run plan --delegate --model opus -f /tmp/p.md",
            f"{cli} spawn --model sonnet general --read-only -p x",
            f"{cli} run explore --permission-mode plan -p x",
            f"{cli} run --model haiku --agent Explore -p x",
            f"{cli} wait explore-abc123",
            f"{cli} status x",
            f"{cli} result x",
            f"{cli} list",
            f"{cli} screen x",
        ):
            with self.subTest(command):
                self.assert_allowed(command, mode="plan")
        for command in (
            f"{cli} run general -p x",
            f"{cli} run --model explore general -p x",
            f"{cli} run --mod explore general -p 'implement X'",
            f"{cli} run --prompt-f /tmp/p.md explore",
            f"{cli} run explore --read -p x",
            f"{cli} run explore --bogus -p x",
            f"{cli} run explore -p x -- --permission-mode bypassPermissions",
            f"{cli} run explore -p x -- --dangerously-skip-permissions",
            f"{cli} run explore -p x -- --disallowedTools ''",
            f"{cli} run plan -p x -- --allowedTools Edit",
            f"{cli} run explore -p x --permission-mode bypassPermissions",
            f"{cli} run explore --effort huge -p x",
            f"{cli} status",
            f"{cli} run general -p x -- --read-only",
            f"{cli} spawn reviewer -p x",
            f"{cli} send x -p y",
            f"{cli} close x",
            f"{cli} gc",
            f"{cli} keys x enter",
        ):
            with self.subTest(command):
                self.assert_silent(command, mode="plan")

    def test_plan_mode_vault_keeper_needs_read_only(self):
        cli = shlex.quote(str(CLI))
        self.assert_allowed(f"{cli} run vault-keeper --agent vault-keeper --read-only -f /tmp/p.md", mode="plan")
        self.assert_silent(f"{cli} run vault-keeper --agent vault-keeper -f /tmp/p.md", mode="plan")
        self.assert_silent(f"{cli} run vault-keeper -f /tmp/p.md", mode="plan")
        self.assert_allowed(f"{cli} run vault-keeper --agent vault-keeper -f /tmp/p.md")

    def test_plan_mode_vault_reviewer_read_only_allowed(self):
        cli = shlex.quote(str(CLI))
        for name in ("vault-reviewer", "agent-vault:vault-reviewer"):
            self.assert_allowed(f"{cli} run vault-reviewer --agent {name} --read-only -f /tmp/p.md", mode="plan")
        self.assert_silent(f"{cli} run vault-reviewer --agent vault-reviewer -f /tmp/p.md", mode="plan")

    def test_opt_outs(self):
        cli = shlex.quote(str(CLI))
        self.assert_silent(f"{cli} status x", env=self.herdr_env(HERDR_AGENTS_AUTO_ALLOW="off"))
        self.assert_silent(f"{cli} status x", env=self.herdr_env(HERDR_AGENTS="off"))
        self.assert_allowed(f"{cli} status x", env=self.make_env())

    def test_fast_path_and_garbage(self):
        self.assert_silent("ls -la")
        for data in ("herdr-agent not json", "[\"herdr-agent\"]", json.dumps({"tool_input": {"command": 5},
                                                                              "x": "herdr-agent"})):
            r = self.run_hook("pre-bash", data, env=self.herdr_env())
            self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_timing_under_100ms(self):
        payload = json.dumps({"permission_mode": "default",
                              "tool_input": {"command": f"{shlex.quote(str(CLI))} run explore -f /tmp/p.md"}})
        fast = json.dumps({"tool_input": {"command": "ls"}})
        for data, expect_out in ((payload, True), (fast, False)):
            best = None
            for _ in range(5):
                t0 = time.perf_counter()
                p = subprocess.run([sys.executable, str(CLI), "hook", "pre-bash"], input=data, env=self.herdr_env(),
                                   capture_output=True, text=True, timeout=30)
                elapsed = time.perf_counter() - t0
                self.assertEqual(bool(p.stdout), expect_out)
                best = elapsed if best is None else min(best, elapsed)
            self.assertLess(best, 0.1, f"pre-bash took {best * 1000:.0f} ms")


class KindRedirectTest(PreAgentCase):
    def kind_env(self, kind, **extra):
        return self.herdr_env(HERDR_AGENT_DEPTH="1", HERDR_AGENT_KIND=kind, HERDR_AGENT_ID=f"{kind}-abc123", **extra)

    def test_orchestrators_redirect_agent_tool(self):
        for kind in ("triage", "research", "planner", "design", "critic", "reproducer", "implementer", "verify",
                     "test-strategy", "test-review", "review"):
            with self.subTest(kind):
                argv = self.command_of(self.denied(self.agent("agent-vault:vault-keeper", env=self.kind_env(kind))))
                self.assertEqual(argv[1:5], ["run", "vault-keeper", "--agent", "agent-vault:vault-keeper"])

    def test_leaf_kinds_not_redirected(self):
        for kind in ("readonly", "writer", "worker", "vault", "verifier", "bogus"):
            with self.subTest(kind):
                self.assertEqual(self.agent("Explore", env=self.kind_env(kind)).stdout, "")

    def test_delegate_leaf_kinds_redirected_like_legacy(self):
        for kind in ("readonly", "worker"):
            with self.subTest(kind):
                self.denied(self.agent("Explore", env=self.kind_env(kind, HERDR_AGENT_MAY_DELEGATE="1")))

    def test_redirect_agrees_with_spawn(self):
        from types import SimpleNamespace
        sys.path.insert(0, str(LIB))
        from herdragent import policy, spawn
        from herdragent.core import CliError
        from herdragent.hooks import pre_tool

        def spawns_any(env):
            for child in policy.ALL_KINDS:
                try:
                    spawn.spawn_kinds(SimpleNamespace(agent=None, read_only=False, kind=child, delegate=False),
                                      "explore", env)
                    return True
                except CliError:
                    pass
            return False
        for kind in (None, "readonly", "worker", "writer", "planner", "implementer"):
            for delegate in (False, True):
                env = {"HERDR_AGENT_DEPTH": "1", "HERDR_AGENT_MAX_DEPTH": "2"}
                if kind:
                    env["HERDR_AGENT_KIND"] = kind
                if delegate:
                    env["HERDR_AGENT_MAY_DELEGATE"] = "1"
                with self.subTest(kind=kind, delegate=delegate):
                    self.assertEqual(pre_tool.may_delegate(env), spawns_any(env))

    def test_legacy_and_main_unchanged(self):
        self.denied(self.agent("Explore", env=self.herdr_env(HERDR_AGENT_DEPTH="1", HERDR_AGENT_MAY_DELEGATE="1")))
        self.denied(self.agent("Explore"))

    def test_plan_without_delegate_for_kinds(self):
        argv = self.command_of(self.denied(self.agent("Plan", env=self.kind_env("planner"))))
        self.assertEqual(argv[1:3], ["run", "plan"])
        self.assertNotIn("--delegate", argv)


class PreBashKindTest(PreBashCase):
    def test_done_and_artifacts_allowed(self):
        cli = shlex.quote(str(CLI))
        for command in (
            f"{cli} done --status approved --result-file /r/.agent-session/s/t/plan.md --path plan=/r/p.md",
            "\"$HERDR_AGENT\" artifacts --task my-task",
            f"{self.link} artifacts",
        ):
            with self.subTest(command):
                self.assert_allowed(command)
        self.assert_silent(f"{self.foreign} done --status approved --result-file /x")

    def review_env(self, **extra):
        adir = self.root / "repo" / ".agent-session" / "s1" / "task"
        adir.mkdir(parents=True, exist_ok=True)
        self.adir = adir
        self.repo = str(adir.parents[2])
        return self.herdr_env(HERDR_AGENT_DEPTH="1", HERDR_AGENT_KIND="review", HERDR_ARTIFACTS_DIR=str(adir),
                              HERDR_AGENT=str(CLI), **extra)

    def test_review_allowed_only_with_out_inside_artifacts_dir(self):
        cli = shlex.quote(str(CLI))
        env = self.review_env()
        inside = f"{self.adir}/review-1.json"
        for command in (
            f"\"$HERDR_AGENT\" review serve --repo {self.repo} --out \"$HERDR_ARTIFACTS_DIR/review-1.json\" --title x",
            f"\"$HERDR_AGENT\" review serve --repo {self.repo} --out \"${{HERDR_ARTIFACTS_DIR}}/review-1.json\"",
            "\"$HERDR_AGENT\" review url --out \"$HERDR_ARTIFACTS_DIR/review-1.json\"",
            f"{self.link} review stop --out \"$HERDR_ARTIFACTS_DIR/review-1.json\"",
            f"{cli} review serve --repo {self.repo} --out {shlex.quote(inside)} --title 'My change'",
            f"{cli} review serve --repo {self.repo} --out={shlex.quote(inside)}",
            f"{cli} review url --out {shlex.quote(inside)}",
            f"{self.link} review stop --out {shlex.quote(inside)}",
        ):
            with self.subTest(command):
                self.assert_allowed(command, env=env)
                self.assert_silent(command, mode="plan", env=env)
        self.assert_denied(f"{self.foreign} review serve --repo {self.repo} --out {shlex.quote(inside)}", env=env)
        self.assert_silent(f"{self.foreign} review serve --repo {self.repo} --out {shlex.quote(inside)}",
                           env=self.review_env(HERDR_AGENTS_BASH_GUARD="off"))

    def test_review_other_out_denied_and_not_auto_allowed(self):
        cli = shlex.quote(str(CLI))
        env = self.review_env()
        unguarded = self.review_env(HERDR_AGENTS_BASH_GUARD="off")
        outside = self.root / "elsewhere"
        outside.mkdir()
        (self.adir / "link").symlink_to(outside)
        for out in (
            "/tmp/x.json",
            f"{self.adir}/../escape.json",
            "\"$HERDR_ARTIFACTS_DIR/../escape.json\"",
            f"{self.adir}-sibling/review-1.json",
            f"{self.adir}/link/review-1.json",
            "\"$HERDR_ARTIFACTS_DIR/link/review-1.json\"",
            "review-1.json",
            "\"$HOME/review-1.json\"",
            "\"$HERDR_ARTIFACTS_DIRX/review-1.json\"",
            "'~/review-1.json'",
        ):
            for sub in (f"serve --repo {self.repo}", "url", "stop"):
                command = f"{cli} review {sub} --out {out}"
                with self.subTest(command):
                    self.assert_denied(command, env=env)
                    self.assert_silent(command, env=unguarded)
        for command in (f"{cli} review serve --repo {self.repo}",
                        f"{cli} review serve --repo {self.repo} --out \"$HERDR_ARTIFACTS_DIR\""):
            with self.subTest(command):
                self.assert_silent(command, env=env)
        inside = f"{self.adir}/review-1.json"
        for command in (
            f"{cli} review serve --repo {self.repo} --out",
            f"{cli} review serve --repo {self.repo} --out {inside} --out /tmp/x.json",
            f"{cli} review serve --repo {self.repo} --out /tmp/x.json --out {inside}",
            f"{cli} review serve --repo {self.repo} --out=/tmp/x.json",
        ):
            with self.subTest(command):
                self.assert_denied(command, env=env)
                self.assert_silent(command, env=unguarded)

    def test_review_not_auto_allowed_without_artifacts_dir(self):
        cli = shlex.quote(str(CLI))
        outside = self.root / "repo" / ".agent-session" / "s1" / "task"
        self.repo = str(self.root / "repo")
        for env in (self.herdr_env(), self.herdr_env(HERDR_ARTIFACTS_DIR=""),
                    self.herdr_env(HERDR_ARTIFACTS_DIR="relative/dir"),
                    self.herdr_env(HERDR_ARTIFACTS_DIR=str(self.root / "plain"))):
            for out in ("\"$HERDR_ARTIFACTS_DIR/review-1.json\"", str(outside / "review-1.json"),
                        str(self.root / "plain" / "review-1.json")):
                command = f"{cli} review serve --repo {self.repo} --out {out}"
                with self.subTest(command=command, env=env.get("HERDR_ARTIFACTS_DIR")):
                    self.assert_silent(command, env=env)

    def test_review_agent_does_not_run_other_cli_forms(self):
        cli = shlex.quote(str(CLI))
        env = self.review_env()
        self.assert_silent(f"{cli} run review --kind review -f /tmp/p.md", mode="plan", env=env)
        self.assert_silent(f"{cli} run review --agent herdr-agents:review-orchestrator -f /tmp/p.md", mode="plan",
                           env=env)

    def test_review_out_with_dotdot_through_symlink_not_auto_allowed(self):
        cli = shlex.quote(str(CLI))
        env = self.review_env()
        outside = self.root / "elsewhere"
        outside.mkdir()
        (self.adir / "link").symlink_to(outside)
        deep = self.adir / "a" / "b"
        deep.mkdir(parents=True)
        (self.adir / "deeplink").symlink_to(deep)
        unguarded = self.review_env(HERDR_AGENTS_BASH_GUARD="off")
        for out in ("\"$HERDR_ARTIFACTS_DIR/link/../../x.json\"", f"{self.adir}/link/../../x.json"):
            command = f"{cli} review serve --repo {self.repo} --out {out}"
            with self.subTest(command):
                self.assert_denied(command, env=env)
                self.assert_silent(command, env=unguarded)
        for out in ("\"$HERDR_ARTIFACTS_DIR/deeplink/../../x.json\"", f"{self.adir}/deeplink/../../x.json",
                    f"{self.adir}/./sub/../review-1.json"):
            command = f"{cli} review serve --repo {self.repo} --out {out}"
            with self.subTest(command):
                self.assert_silent(command, env=env)

    def test_review_expose_only_off_auto_allowed(self):
        cli = shlex.quote(str(CLI))
        env = self.review_env()
        base = f"{cli} review serve --repo {self.repo} --out \"$HERDR_ARTIFACTS_DIR/review-1.json\""
        for extra in ("", " --expose off", " --expose=off"):
            with self.subTest(extra):
                self.assert_allowed(base + extra, env=env)
        for extra in (" --expose tailscale-serve", " --expose=auto", " --expose tailnet-ip", " --expose",
                      " --expose=", " --expose off --expose auto"):
            with self.subTest(extra):
                self.assert_silent(base + extra, env=env)

    def test_review_repo_must_be_inside_cwd(self):
        cli = shlex.quote(str(CLI))
        env = self.review_env()
        other = self.root / "other"
        other.mkdir()
        out = "--out \"$HERDR_ARTIFACTS_DIR/review-1.json\""
        for repo in (self.repo, f"{self.repo}/sub", "sub", "."):
            with self.subTest(repo=repo):
                self.assert_allowed(f"{cli} review serve --repo {repo} {out}", env=env)
        self.assert_allowed(f"{cli} review serve --repo={self.repo} --repo sub {out}", env=env)
        for repo in (str(other), "/", "..", f"{self.repo}/../other", str(self.root), "~", "$HOME"):
            with self.subTest(repo=repo):
                self.assert_silent(f"{cli} review serve --repo {shlex.quote(repo)} {out}", env=env)
        self.assert_silent(f"{cli} review serve --repo {self.repo} --repo {other} {out}", env=env)
        self.assert_silent(f"{cli} review serve --repo={other} {out}", env=env)
        self.assert_silent(f"{cli} review serve --repo {out}", env=env)

    def test_review_repo_symlink_out_of_cwd_not_auto_allowed(self):
        cli = shlex.quote(str(CLI))
        env = self.review_env()
        other = self.root / "other"
        other.mkdir()
        (self.root / "repo" / "escape").symlink_to(other)
        self.assert_silent(
            f"{cli} review serve --repo escape --out \"$HERDR_ARTIFACTS_DIR/review-1.json\"", env=env)

    def test_review_repo_without_payload_cwd_not_auto_allowed(self):
        cli = shlex.quote(str(CLI))
        env = self.review_env()
        payload = {"session_id": "s1", "tool_name": "Bash", "permission_mode": "default",
                   "tool_input": {"command": f"{cli} review serve --repo {self.repo} "
                                              "--out \"$HERDR_ARTIFACTS_DIR/review-1.json\"", "description": "x"}}
        r = self.run_hook("pre-bash", payload, env=env)
        self.assertEqual(r.stdout, "")
        payload["tool_input"]["command"] = f"{cli} review url --out \"$HERDR_ARTIFACTS_DIR/review-1.json\""
        r = self.run_hook("pre-bash", payload, env=env)
        self.assertTrue(r.stdout)

    def test_review_orchestrator_documented_command_allowed(self):
        env = self.review_env()
        self.assert_allowed(
            f"\"$HERDR_AGENT\" review serve --repo {self.repo} "
            "--out \"$HERDR_ARTIFACTS_DIR/review-2.json\" --title \"Review: my change\"", env=env)
        self.assert_silent(
            f"\"$HERDR_AGENT\" review serve --repo {self.repo} "
            "--out \"$HERDR_ARTIFACTS_DIR/review-2.json\" --title x", mode="plan", env=env)

    def test_plan_mode_planner_and_research_by_agent(self):
        cli = shlex.quote(str(CLI))
        for agent in ("herdr-agents:planner-orchestrator", "planner-orchestrator",
                      "herdr-agents:research-orchestrator"):
            with self.subTest(agent):
                self.assert_allowed(f"{cli} run planner --agent {agent} -f /tmp/p.md", mode="plan")
        for agent in ("herdr-agents:implementer-orchestrator", "herdr-agents:design-orchestrator",
                      "herdr-agents:verify-orchestrator", "herdr-agents:triage-researcher",
                      "herdr-agents:reproducer-orchestrator", "herdr-agents:test-strategy-orchestrator",
                      "herdr-agents:test-review-orchestrator", "herdr-agents:review-orchestrator"):
            with self.subTest(agent):
                self.assert_silent(f"{cli} run x --agent {agent} -f /tmp/p.md", mode="plan")
        self.assert_silent(f"{cli} run planner --agent herdr-agents:planner-orchestrator -f /tmp/p.md "
                           "--permission-mode bypassPermissions", mode="plan")
        self.assert_silent(f"{cli} run planner --agent herdr-agents:planner-orchestrator -f /tmp/p.md "
                           "-- --dangerously-skip-permissions", mode="plan")

    def test_plan_mode_by_explicit_kind(self):
        cli = shlex.quote(str(CLI))
        for command in (
            f"{cli} run planner-orchestrator --agent herdr-agents:planner-orchestrator --kind planner -f /tmp/p.md",
            f"{cli} run planner-orchestrator --kind planner -f /tmp/p.md",
            f"{cli} run research --kind research -f /tmp/p.md",
            f"{cli} run general --kind readonly -f /tmp/p.md",
        ):
            with self.subTest(command):
                self.assert_allowed(command, mode="plan")
        for command in (
            f"{cli} run explore --kind writer -f /tmp/p.md",
            f"{cli} run plan --kind worker -f /tmp/p.md",
            f"{cli} run x --kind implementer -f /tmp/p.md",
            f"{cli} run x --kind bogus -f /tmp/p.md",
            f"{cli} run x --kin planner -f /tmp/p.md",
        ):
            with self.subTest(command):
                self.assert_silent(command, mode="plan")


class PreBashGuardTest(PreBashCase):
    GUARDED = ("triage", "research", "planner", "design", "critic", "implementer", "test-strategy",
               "test-review", "review")
    UNGUARDED = ("verify", "reproducer", "writer", "worker", "readonly", "vault", "verifier", "legacy")

    def setUp(self):
        super().setUp()
        self.adir = self.root / "repo" / ".agent-session" / "s1" / "task"
        self.adir.mkdir(parents=True)

    def kind_env(self, kind="implementer", **extra):
        extra.setdefault("CLAUDE_PROJECT_DIR", str(self.root / "repo"))
        return self.herdr_env(HERDR_AGENT_DEPTH="1", HERDR_AGENT_KIND=kind, HERDR_ARTIFACTS_DIR=str(self.adir),
                              HERDR_AGENT=str(CLI), **extra)

    def monitor(self, tool_input, env):
        payload = {"session_id": "s1", "tool_name": "Monitor", "permission_mode": "default",
                   "cwd": str(self.root / "repo"), "tool_input": tool_input}
        r = self.run_hook("pre-bash", payload, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_deny_shape_for_every_guarded_kind(self):
        for kind in self.GUARDED:
            for command in ("sed -i x /repo/a.py", "echo x > /repo/a.py", "git checkout -- a.py", "rm -rf /repo"):
                with self.subTest(kind=kind, command=command):
                    reason = self.assert_denied(command, env=self.kind_env(kind))
                    self.assertTrue(reason.startswith(f"Orchestrator Bash guard ({kind}): "), reason)
                    self.assertTrue(reason.endswith("Delegate file changes to a writer agent."), reason)

    def test_unguarded_kinds_and_main_not_denied(self):
        envs = [(kind, self.kind_env(kind)) for kind in self.UNGUARDED]
        envs += [("main-herdr", self.herdr_env()), ("main", self.make_env()),
                 ("main-with-artifacts", self.herdr_env(HERDR_ARTIFACTS_DIR=str(self.adir)))]
        for name, env in envs:
            for command in ("sed -i x /repo/a.py", "echo x > /repo/a.py", "rm -rf /repo/build"):
                with self.subTest(kind=name, command=command):
                    self.assert_silent(command, env=env)

    def test_read_only_command_passes_without_decision(self):
        for command in ("git status --short", "ls -la /repo", "grep -rn x /repo | head -5"):
            with self.subTest(command):
                self.assert_silent(command, env=self.kind_env())

    def test_monitor_guarded_like_bash(self):
        command = {"command": "sed -i x /repo/a.py", "description": "x"}
        reason = self.guard_reason(self.monitor(command, self.kind_env("implementer")))
        self.assertTrue(reason.startswith("Orchestrator Bash guard (implementer): "), reason)
        self.assertEqual(self.monitor(command, self.kind_env("writer")).stdout, "")
        self.assertEqual(self.monitor({"ws": "w1"}, self.kind_env("implementer")).stdout, "")
        self.guard_reason(self.monitor("sed -i x /repo/a.py", self.kind_env("implementer")))
        self.guard_reason(self.monitor({"command": 5}, self.kind_env("implementer")))

    def test_monitor_never_auto_allowed(self):
        cli = shlex.quote(str(CLI))
        for env in (self.kind_env("implementer"), self.kind_env("writer"), self.herdr_env(), self.make_env()):
            for command in (f"{cli} status x", "\"$HERDR_AGENT\" artifacts", f"{self.link} artifacts"):
                with self.subTest(kind=env.get("HERDR_AGENT_KIND"), command=command):
                    self.assertEqual(self.monitor({"command": command}, env).stdout, "")
        self.assert_allowed(f"{cli} status x", env=self.kind_env("implementer"))

    def test_opt_outs(self):
        for extra in ({"HERDR_AGENTS_BASH_GUARD": "off"}, {"HERDR_AGENTS": "off"}):
            with self.subTest(extra):
                env = self.kind_env("implementer", **extra)
                self.assert_silent("sed -i x /repo/a.py", env=env)
                self.assertEqual(self.monitor({"command": "sed -i x /repo/a.py"}, env).stdout, "")
        self.assert_denied("sed -i x /repo/a.py", env=self.kind_env("implementer", HERDR_AGENTS_BASH_GUARD="on"))

    def test_garbage_payload_denies(self):
        for raw in ("not json", "[]", "5", json.dumps({"tool_name": "Bash", "tool_input": "ls"}),
                    json.dumps({"tool_name": "Bash", "tool_input": {"command": 5}}),
                    json.dumps({"tool_name": "Bash", "tool_input": {}}), json.dumps({"tool_name": "Bash"})):
            with self.subTest(raw):
                r = self.run_hook("pre-bash", raw, env=self.kind_env("planner"))
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertTrue(self.guard_reason(r).startswith("Orchestrator Bash guard (planner): "))
        for raw in ("not json", json.dumps({"tool_name": "Bash", "tool_input": "ls"})):
            with self.subTest(raw=raw, kind="writer"):
                self.assertEqual(self.run_hook("pre-bash", raw, env=self.kind_env("writer")).stdout, "")

    def test_guard_exception_fails_closed(self):
        if str(LIB) not in sys.path:
            sys.path.insert(0, str(LIB))
        from herdragent.hooks import bash_guard, pre_tool
        raw = json.dumps({"tool_name": "Bash", "cwd": str(self.root / "repo"), "tool_input": {"command": "ls"}})
        out = StringIO()
        with mock.patch.object(bash_guard, "check", side_effect=RuntimeError("boom")), redirect_stdout(out):
            pre_tool.pre_bash(raw, self.kind_env("implementer"))
        decision = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertTrue(decision["permissionDecisionReason"].startswith("Orchestrator Bash guard (implementer): "),
                        decision["permissionDecisionReason"])

    def test_allowed_cli_commands_keep_auto_allow(self):
        for kind in ("implementer", "planner", "review"):
            env = self.kind_env(kind)
            for command in (
                "\"$HERDR_AGENT\" done --status done --result-file \"$HERDR_ARTIFACTS_DIR/implementation-1.md\"",
                f"{shlex.quote(str(CLI))} done --status approved --result-file {self.adir}/plan.md",
                "\"$HERDR_AGENT\" artifacts",
            ):
                with self.subTest(kind=kind, command=command):
                    self.assert_allowed(command, env=env)

    def test_kind_reset_launch_denied(self):
        command = ("HERDR_AGENT_KIND= HERDR_AGENT_DEPTH=0 \"$HERDR_AGENT\" run x --kind legacy "
                   "--prompt-file /tmp/p.md")
        reason = self.assert_denied(command, env=self.kind_env("planner"))
        self.assertIn("HERDR_AGENT_KIND", reason)
        self.assertTrue(reason.startswith("Orchestrator Bash guard (planner): "))

    def test_guarded_timing_under_300ms(self):
        data = json.dumps({"tool_name": "Bash", "cwd": str(self.root / "repo"),
                           "tool_input": {"command": "git status --short && git diff --stat"}})
        best = None
        for _ in range(5):
            t0 = time.perf_counter()
            p = subprocess.run([sys.executable, str(CLI), "hook", "pre-bash"], input=data,
                               env=self.kind_env("implementer"), capture_output=True, text=True, timeout=30)
            elapsed = time.perf_counter() - t0
            self.assertEqual(p.stdout, "")
            best = elapsed if best is None else min(best, elapsed)
        self.assertLess(best, 0.3, f"guarded pre-bash took {best * 1000:.0f} ms")


class PreWriteTest(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "repo"
        self.adir = self.repo / ".agent-session" / "s1" / "task"
        self.adir.mkdir(parents=True)

    def kind_env(self, kind="planner", adir=None, **extra):
        return self.herdr_env(HERDR_AGENT_DEPTH="1", HERDR_AGENT_KIND=kind, HERDR_AGENT_ID=f"{kind}-abc123",
                              HERDR_ARTIFACTS_DIR=str(self.adir if adir is None else adir), **extra)

    def hook(self, path, tool="Write", env=None, raw=None):
        if raw is None:
            key = "notebook_path" if tool == "NotebookEdit" else "file_path"
            raw = json.dumps({"session_id": "s1", "tool_name": tool, "permission_mode": "plan",
                              "cwd": str(self.repo), "tool_input": {key: str(path), "content": "x"}})
        code = (f"import sys; sys.path.insert(0, {str(LIB)!r}); from herdragent.hooks import pre_tool; "
                "sys.exit(pre_tool.main(['pre-write']))")
        proc = subprocess.run([sys.executable, "-c", code], input=raw, capture_output=True, text=True, timeout=30,
                              env=env if env is not None else self.kind_env())
        r = Result(proc)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def decision(self, *a, **kw):
        r = self.hook(*a, **kw)
        return r.json()["hookSpecificOutput"]["permissionDecision"] if r.stdout else None

    def test_inside_allowed(self):
        for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            for path in (self.adir / "plan.md", self.adir / "mockups" / "new" / "a.html", self.adir):
                with self.subTest(tool=tool, path=path):
                    self.assertEqual(self.decision(path, tool=tool), "allow")

    def test_outside_denied(self):
        for path in (self.repo / "src.py", self.repo / ".agent-session" / "s1" / "other.md",
                     self.adir / ".." / "x.md", self.adir / ".." / "task-evil" / "x.md", "/etc/passwd"):
            with self.subTest(path=path):
                r = self.hook(path)
                out = r.json()["hookSpecificOutput"]
                self.assertEqual(out["permissionDecision"], "deny")
                self.assertIn("artifacts directory", out["permissionDecisionReason"])

    def test_symlink_escape_denied(self):
        outside = self.repo / "secret"
        outside.mkdir()
        (self.adir / "link").symlink_to(outside)
        (self.adir / "flink").symlink_to(self.repo / "code.py")
        self.assertEqual(self.decision(self.adir / "link" / "x.md"), "deny")
        self.assertEqual(self.decision(self.adir / "flink"), "deny")

    def test_symlinked_artifacts_dir_resolved(self):
        alias = self.root / "alias"
        alias.symlink_to(self.adir)
        self.assertEqual(self.decision(self.adir / "p.md", env=self.kind_env(adir=alias)), "allow")
        self.assertEqual(self.decision(alias / "p.md"), "allow")

    def test_fail_closed(self):
        self.assertEqual(self.decision("plan.md"), "deny")
        self.assertEqual(self.decision(self.adir / "p.md", env=self.kind_env(adir="")), "deny")
        self.assertEqual(self.decision(self.adir / "p.md", env=self.kind_env(adir="relative/dir")), "deny")
        self.assertEqual(self.decision(self.repo / "p.md", env=self.kind_env(adir=self.repo)), "deny")
        for raw in ("nope", "[]", json.dumps({"tool_name": "Write", "tool_input": "x"}),
                    json.dumps({"tool_name": "Write", "tool_input": {"file_path": 5}})):
            with self.subTest(raw):
                self.assertEqual(self.decision(None, raw=raw), "deny")

    def test_reproducer_guarded(self):
        env = self.kind_env("reproducer")
        self.assertEqual(self.decision(self.adir / "reproduction" / "bug.md", env=env), "allow")
        self.assertEqual(self.decision(self.repo / "src.py", env=env), "deny")
        self.assertEqual(self.decision(self.adir / "p.md", env=self.kind_env("reproducer", adir="")), "deny")

    def test_test_kinds_guarded(self):
        for kind in ("test-strategy", "test-review", "review"):
            with self.subTest(kind):
                env = self.kind_env(kind)
                self.assertEqual(self.decision(self.adir / "notes.md", env=env), "allow")
                self.assertEqual(self.decision(self.repo / "src.py", env=env), "deny")
                self.assertEqual(self.decision(self.adir / "p.md", env=self.kind_env(kind, adir="")), "deny")

    def test_only_orchestrator_kinds_guarded(self):
        for kind in ("writer", "worker", "readonly", "vault", "verifier", "legacy", "bogus"):
            with self.subTest(kind):
                self.assertIsNone(self.decision(self.repo / "src.py", env=self.kind_env(kind)))
        self.assertIsNone(self.decision(self.repo / "src.py", env=self.herdr_env()))
        self.assertIsNone(self.decision(self.repo / "src.py", env=self.make_env()))

    def test_implementer_write_scope(self):
        env = self.kind_env("implementer")
        for tool in ("Write", "Edit"):
            for path in (self.adir / "prompts" / "x.md", self.adir / "prompts" / "sub" / "y.md",
                         self.adir / "implementation-3.md"):
                with self.subTest(tool=tool, path=path):
                    self.assertEqual(self.decision(path, tool=tool, env=env), "allow")
            for path in (self.adir / "plan.md", self.adir / "implementation-x.md", self.adir / "notes.md",
                         self.adir / "fix-tasks-1.md", self.adir / "prompts"):
                with self.subTest(tool=tool, path=path):
                    out = self.hook(path, tool=tool, env=env).json()["hookSpecificOutput"]
                    self.assertEqual(out["permissionDecision"], "deny")
                    self.assertIn("implementer may write only prompts/ and implementation-<n>.md",
                                  out["permissionDecisionReason"])
        self.assertEqual(self.decision(self.repo / "src.py", env=env), "deny")

    def test_planner_write_scope_unchanged(self):
        env = self.kind_env("planner")
        for path in (self.adir / "plan.md", self.adir / "notes.md", self.adir / "implementation-x.md"):
            with self.subTest(path=path):
                self.assertEqual(self.decision(path, env=env), "allow")

    def test_opt_outs(self):
        env = self.kind_env(HERDR_AGENTS_AUTO_ALLOW="off")
        self.assertIsNone(self.decision(self.adir / "p.md", env=env))
        self.assertEqual(self.decision(self.repo / "src.py", env=env), "deny")
        self.assertIsNone(self.decision(self.repo / "src.py", env=self.kind_env(HERDR_AGENTS="off")))



class PreAskTest(IsolatedTestCase):
    ROOT = "root-sid-1"

    def setUp(self):
        super().setUp()
        self.wt_state = self.root / "wt-state"

    def write_state(self, mode=None, raw=None):
        path = self.wt_state / "sessions" / f"{self.ROOT}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        if raw is None:
            raw = json.dumps({"version": 1, "root_session_id": self.ROOT, "status": "active", "mode": "single",
                              "repos": [], "autonomy": mode})
        path.write_text(raw, encoding="utf-8")

    def ask(self, kind, root=ROOT, session_id="child-own", raw=None, **extra):
        env = self.herdr_env(AGENT_WORKTREE_STATE_DIR=str(self.wt_state), **extra)
        if kind:
            env.update(HERDR_AGENT_KIND=kind, HERDR_AGENT_DEPTH="1", HERDR_AGENT_ID=f"{kind}-1")
        if root:
            env["HERDR_ROOT_SESSION_ID"] = root
        payload = raw if raw is not None else {
            "session_id": session_id, "tool_name": "AskUserQuestion", "tool_input": {"questions": []}}
        r = self.run_hook("pre-ask", payload, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def assert_denied(self, r):
        self.assertEqual(r.json(), {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": "auto mode: decide yourself (see the Task autonomy block for the default) "
                                        "and record it with agent-report note decision",
        }})

    def test_matches_may_ask_table(self):
        sys.path.insert(0, str(LIB))
        from herdragent import autonomy
        kinds = ("implementer", "critic", "test-strategy", "test-review", "design", "verify", "planner", "triage",
                 "research", "reproducer", "review", "writer")
        for mode in ("auto", "full-auto"):
            self.write_state(mode)
            for kind in kinds:
                with self.subTest(mode=mode, kind=kind):
                    r = self.ask(kind)
                    if autonomy.may_ask(kind, mode):
                        self.assertEqual(r.stdout, "")
                    else:
                        self.assert_denied(r)

    def test_forbidden_examples(self):
        self.write_state("auto")
        self.assert_denied(self.ask("implementer"))
        self.assertEqual(self.ask("verify").stdout, "")
        self.write_state("full-auto")
        self.assert_denied(self.ask("verify"))
        self.assert_denied(self.ask("design"))
        self.assertEqual(self.ask("planner").stdout, "")

    def test_main_is_silent(self):
        self.write_state("full-auto")
        self.assertEqual(self.ask("", root=None, session_id=self.ROOT).stdout, "")

    def test_silent_without_mode(self):
        for name, setup in (("no state", lambda: None), ("interactive", lambda: self.write_state("interactive")),
                            ("old state", lambda: self.write_state(None)),
                            ("broken json", lambda: self.write_state(raw="{x"))):
            with self.subTest(name):
                setup()
                self.assertEqual(self.ask("implementer").stdout, "")

    def test_root_from_payload_when_env_missing(self):
        self.write_state("auto")
        self.assert_denied(self.ask("implementer", root=None, session_id=self.ROOT))
        self.assertEqual(self.ask("implementer", root=None, session_id="other").stdout, "")

    def test_garbage_payload_and_master_switch(self):
        self.write_state("auto")
        self.assert_denied(self.ask("implementer", raw="not json"))
        self.assertEqual(self.ask("implementer", HERDR_AGENTS="off").stdout, "")


if __name__ == "__main__":
    unittest.main()
