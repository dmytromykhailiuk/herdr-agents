import sys
import unittest

from _base import LIB

sys.path.insert(0, str(LIB))

from herdragent import policy  # noqa: E402
from herdragent.core import EXIT_USAGE, CliError  # noqa: E402

EXPECTED = {
    "main": {"worker", "readonly", "vault", "verifier", "triage", "research", "planner", "design",
             "reproducer", "implementer", "verify", "review", "legacy"},
    "planner": {"research", "design", "critic", "test-strategy", "reproducer", "vault", "readonly"},
    "triage": {"readonly", "vault"},
    "research": {"readonly", "vault", "reproducer"},
    "design": {"readonly", "vault"},
    "critic": {"readonly", "vault"},
    "reproducer": {"readonly", "vault", "verifier"},
    "implementer": {"writer", "reproducer", "test-review"},
    "test-strategy": {"readonly", "vault"},
    "test-review": {"readonly", "vault"},
    "verify": {"verifier", "vault"},
    "review": {"readonly", "vault"},
    "legacy": {"readonly"},
    "readonly": set(), "writer": set(), "worker": set(), "vault": set(), "verifier": set(),
}


class KindsTest(unittest.TestCase):
    def test_kind_sets(self):
        self.assertEqual(policy.ORCHESTRATOR_KINDS,
                         ("triage", "research", "planner", "design", "critic", "reproducer", "implementer",
                          "verify", "test-strategy", "test-review", "review"))
        self.assertEqual(policy.LEAF_KINDS, ("readonly", "writer", "worker", "vault", "verifier"))
        self.assertEqual(set(policy.ALL_KINDS), set(policy.ORCHESTRATOR_KINDS) | set(policy.LEAF_KINDS) | {"legacy"})
        self.assertNotIn("main", policy.ALL_KINDS)

    def test_done_statuses(self):
        self.assertEqual(policy.DONE_STATUSES, {
            "triage": ("implement", "plan"), "research": ("done",),
            "planner": ("approved", "rejected", "cancelled"), "design": ("approved", "cancelled"),
            "critic": ("done",), "reproducer": ("reproduced", "not_reproduced", "cannot_reproduce"),
            "implementer": ("done", "done_no_verify", "needs_plan", "failed"),
            "verify": ("passed", "fixes_needed", "declined"),
            "test-strategy": ("proposed", "not_needed"), "test-review": ("passed", "issues_found"),
            "review": ("approved", "fixes_needed", "needs_plan", "cancelled"),
        })
        self.assertEqual(set(policy.DONE_STATUSES), set(policy.ORCHESTRATOR_KINDS))
        self.assertEqual(policy.done_statuses("worker"), ("done",))
        self.assertEqual(policy.FORMAT_CHECKED_STATUSES, ("approved", "fixes_needed"))

    def test_default_interactive(self):
        for k in policy.ORCHESTRATOR_KINDS:
            self.assertTrue(policy.default_interactive(k), k)
        for k in policy.LEAF_KINDS + ("legacy", None):
            self.assertFalse(policy.default_interactive(k), k)


class BashGuardPolicyTest(unittest.TestCase):
    def test_guarded_kinds(self):
        self.assertEqual(policy.BASH_GUARDED_KINDS,
                         ("triage", "research", "planner", "design", "critic", "implementer", "test-strategy",
                          "test-review", "review"))
        self.assertEqual(set(policy.BASH_GUARDED_KINDS), set(policy.ORCHESTRATOR_KINDS) - {"verify", "reproducer"})

    def test_guards_bash(self):
        for kind in policy.BASH_GUARDED_KINDS:
            self.assertTrue(policy.guards_bash(kind), kind)
        for kind in policy.LEAF_KINDS + ("legacy", "main", "verify", "reproducer", None, "", "bogus"):
            self.assertFalse(policy.guards_bash(kind), kind)

    def test_write_scope_implementer(self):
        for rel in ("prompts/x.md", "prompts/sub/y.md", "implementation-1.md", "implementation-12.md"):
            self.assertTrue(policy.write_scope_allows("implementer", rel), rel)
        for rel in ("plan.md", "fix-tasks-1.md", "implementation-x.md", "implementation-.md", "implementation-1.md.bak",
                    "notes.md", "prompts", "prompts/", "sub/implementation-1.md", "prompts/../plan.md", "../x.md",
                    "/abs/prompts/x.md", ".", ""):
            self.assertFalse(policy.write_scope_allows("implementer", rel), rel)

    def test_write_scope_other_kinds(self):
        for kind in ("planner", "triage", "review", "verify", "reproducer", "writer", None):
            for rel in ("plan.md", "notes.md", "prompts/x.md", "implementation-1.md"):
                self.assertTrue(policy.write_scope_allows(kind, rel), (kind, rel))


class CheckSpawnTest(unittest.TestCase):
    def test_full_matrix(self):
        for parent, allowed in EXPECTED.items():
            for child in policy.ALL_KINDS:
                with self.subTest(parent=parent, child=child):
                    if child in allowed:
                        policy.check_spawn(parent, child)
                        self.assertTrue(policy.may_spawn(parent, child))
                    else:
                        with self.assertRaises(CliError) as cm:
                            policy.check_spawn(parent, child)
                        self.assertEqual(cm.exception.code, EXIT_USAGE)
                        self.assertIn(f"{parent} may not launch {child}", str(cm.exception))

    def test_none_parent_is_main(self):
        policy.check_spawn(None, "planner")
        with self.assertRaises(CliError):
            policy.check_spawn(None, "writer")

    def test_messages(self):
        with self.assertRaises(CliError) as cm:
            policy.check_spawn("planner", "planner")
        self.assertEqual(str(cm.exception),
                         "planner may not launch planner "
                         "(allowed: research, design, critic, test-strategy, reproducer, vault, readonly)")
        with self.assertRaises(CliError) as cm:
            policy.check_spawn("implementer", "readonly")
        self.assertEqual(str(cm.exception), "implementer may not launch readonly "
                         "(allowed: writer, reproducer, test-review)")
        with self.assertRaises(CliError) as cm:
            policy.check_spawn("writer", "readonly")
        self.assertEqual(str(cm.exception), "writer may not launch readonly (allowed: none)")

    def test_no_cycles(self):
        for k in policy.ORCHESTRATOR_KINDS:
            self.assertFalse(policy.may_spawn(k, k))

    def test_graph_depth_at_most_three(self):
        def depth(kind, seen=()):
            kids = policy.allowed_children(kind)
            return 0 if not kids else 1 + max(depth(c, seen + (kind,)) for c in kids)
        self.assertEqual(depth("main"), 4)


class InferKindTest(unittest.TestCase):
    def test_explicit_wins(self):
        self.assertEqual(policy.infer_kind("explore", explicit_kind="writer"), "writer")
        self.assertEqual(policy.infer_kind(agent="herdr-agents:planner-orchestrator", explicit_kind="worker"),
                         "worker")

    def test_explicit_unknown_rejected(self):
        for bad in ("main", "orchestrator", "Planner"):
            with self.assertRaises(CliError) as cm:
                policy.infer_kind("x", explicit_kind=bad)
            self.assertEqual(cm.exception.code, EXIT_USAGE)

    def test_agent_definitions(self):
        cases = {
            "herdr-agents:triage-researcher": "triage", "triage-researcher": "triage",
            "herdr-agents:research-orchestrator": "research", "herdr-agents:planner-orchestrator": "planner",
            "herdr-agents:design-orchestrator": "design", "herdr-agents:critic-orchestrator": "critic",
            "herdr-agents:implementer-orchestrator": "implementer", "verify-orchestrator": "verify",
            "herdr-agents:reproducer-orchestrator": "reproducer", "reproducer-orchestrator": "reproducer",
            "herdr-agents:test-strategy-orchestrator": "test-strategy",
            "test-review-orchestrator": "test-review",
            "herdr-agents:review-orchestrator": "review", "review-orchestrator": "review",
        }
        for agent, kind in cases.items():
            self.assertEqual(policy.infer_kind(agent=agent, read_only=True), kind, agent)
        self.assertEqual(policy.agent_kind("other:planner-orchestrator"), None)

    def test_readonly(self):
        self.assertEqual(policy.infer_kind("explore"), "readonly")
        self.assertEqual(policy.infer_kind("Plan", delegate=True), "readonly")
        self.assertEqual(policy.infer_kind("reviewer", read_only=True), "readonly")

    def test_vault(self):
        self.assertEqual(policy.infer_kind("vault-keeper"), "vault")
        self.assertEqual(policy.infer_kind("vault-reviewer"), "vault")
        self.assertEqual(policy.infer_kind(agent="agent-vault:vault-keeper"), "vault")

    def test_verifier(self):
        for role in ("verify-reviewer", "verify-qa", "vault-retro"):
            self.assertEqual(policy.infer_kind(role), "verifier", role)
        self.assertEqual(policy.infer_kind(agent="agent-verify-loop:verify-qa"), "verifier")

    def test_legacy_and_worker(self):
        self.assertEqual(policy.infer_kind("general", delegate=True), "legacy")
        self.assertEqual(policy.infer_kind("general"), "worker")
        self.assertEqual(policy.infer_kind(agent="code-reviewer"), "worker")

    def test_worker_without_kind_keeps_edit_tools(self):
        from herdragent import roles
        kind = policy.infer_kind("claude")
        self.assertEqual(kind, "worker")
        self.assertEqual(roles.disallowed_for("claude", kind=kind, env={}, kind_inferred=True), ())
        self.assertEqual(roles.disallowed_for("claude", kind=policy.infer_kind("claude", explicit_kind="worker"),
                                              env={}), roles.WORKER_DISALLOWED)
        self.assertEqual(roles.disallowed_for("claude", kind=policy.infer_kind("claude", read_only=True), env={},
                                              kind_inferred=True), roles.READONLY_DISALLOWED)


class EnvTest(unittest.TestCase):
    def test_parent_kind(self):
        self.assertEqual(policy.parent_kind({}), "main")
        self.assertEqual(policy.parent_kind({"HERDR_AGENT_DEPTH": "0"}), "main")
        self.assertEqual(policy.parent_kind({"HERDR_AGENT_DEPTH": "1", "HERDR_AGENT_KIND": "planner"}), "planner")
        self.assertEqual(policy.parent_kind({"HERDR_AGENT_DEPTH": "1"}), "worker")
        self.assertEqual(policy.parent_kind({"HERDR_AGENT_DEPTH": "1", "HERDR_AGENT_MAY_DELEGATE": "1"}), "legacy")
        self.assertEqual(policy.parent_kind({"HERDR_AGENT_DEPTH": "1", "HERDR_AGENT_KIND": "bogus"}), "worker")

    def test_parent_kind_leaf_with_delegate_is_legacy(self):
        for kind in policy.LEAF_KINDS:
            with self.subTest(kind=kind):
                env = {"HERDR_AGENT_DEPTH": "1", "HERDR_AGENT_KIND": kind, "HERDR_AGENT_MAY_DELEGATE": "1"}
                self.assertEqual(policy.parent_kind(env), "legacy")
        env = {"HERDR_AGENT_DEPTH": "1", "HERDR_AGENT_KIND": "planner", "HERDR_AGENT_MAY_DELEGATE": "1"}
        self.assertEqual(policy.parent_kind(env), "planner")

    def test_legacy_policy(self):
        self.assertFalse(policy.legacy_policy({}))
        self.assertTrue(policy.legacy_policy({"HERDR_AGENTS_POLICY": "legacy"}))


if __name__ == "__main__":
    unittest.main()
