import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import LIB, REPO  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent import context, core  # noqa: E402

CLI = "/opt/plug ins/herdr-agents/0.1.0/skills/herdr-agent/bin/herdr-agent"
QUOTED = "'" + CLI + "'"
PLAIN_CLI = "/opt/herdr-agents/bin/herdr-agent"
FORBIDDEN = re.compile(r"vault|vloop|verify-loop|taskflow|/task-|-claude\b|~/\.claude/skills", re.I)


class OrchestratorSkillTest(unittest.TestCase):
    def setUp(self):
        self.text = (REPO / "skills" / "orchestrator" / "SKILL.md").read_text(encoding="utf-8")

    def test_frontmatter(self):
        self.assertTrue(self.text.startswith("---\nname: orchestrator\ndescription: "))

    def test_generic(self):
        self.assertIsNone(FORBIDDEN.search(self.text))
        self.assertNotIn("Lessons from past retros", self.text)

    def test_placeholder_and_plan_mode(self):
        self.assertIn("{{HERDR_AGENT}} run explore", self.text)
        self.assertIn("{{HERDR_AGENT}} run plan --delegate", self.text)
        for heading in ("## Model and effort", "## Decomposition", "## Prompt contract", "## Context hygiene",
                        "## Opt-out", "## Plan mode"):
            self.assertIn(heading, self.text)

    def test_auto_modes_section_is_in_the_core_before_reference(self):
        self.assertIn("\n## Auto modes\n", self.text)
        self.assertIn("\n## Reference\n", self.text)
        self.assertLess(self.text.index("\n## Auto modes\n"), self.text.index("\n## Reference\n"))


class HerdrAgentSkillTest(unittest.TestCase):
    def setUp(self):
        self.text = (REPO / "skills" / "herdr-agent" / "SKILL.md").read_text(encoding="utf-8")

    def test_frontmatter(self):
        self.assertTrue(self.text.startswith("---\nname: herdr-agent\ndescription: "))

    def test_generic(self):
        self.assertIsNone(FORBIDDEN.search(self.text))
        self.assertNotIn("{{HERDR_AGENT}}", self.text)

    def test_documents_features(self):
        for needle in ("`explore`", "`plan`", "--read-only", "--agent NAME", "## Plan mode", "$HERDR_AGENT",
                       "herdr-agent path", "## Model and effort", "| 7 | api_error", "herdr status", "doctor"):
            self.assertIn(needle, self.text)


class OrchestratorBodyTest(unittest.TestCase):
    def test_strips_frontmatter_and_substitutes(self):
        body = context.orchestrator_body(CLI)
        self.assertTrue(body.startswith("# Orchestrator mode"))
        self.assertNotIn("name: orchestrator", body)
        self.assertNotIn("{{HERDR_AGENT}}", body)
        self.assertIn(QUOTED + " run planner", body)

    def test_plain_path_unquoted(self):
        self.assertIn(PLAIN_CLI + " run planner", context.orchestrator_body(PLAIN_CLI))

    def test_reference_is_not_injected(self):
        body = context.orchestrator_body(CLI)
        self.assertNotIn(context.REFERENCE_HEADING, body)
        self.assertNotIn("### Decomposition", body)
        skill = (REPO / "skills" / "orchestrator" / "SKILL.md").resolve()
        self.assertIn(f"Reference section of `{skill}`", body)
        self.assertNotIn("{{SKILL_PATH}}", body)

    def test_custom_skill_reference_cut(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "SKILL.md"
            p.write_text("core {{HERDR_AGENT}} at {{SKILL_PATH}}\n\n## Reference\n\nlong part\n", encoding="utf-8")
            self.assertEqual(context.orchestrator_body(PLAIN_CLI, p), f"core {PLAIN_CLI} at {p.resolve()}")

    def test_missing_skill_file(self):
        self.assertEqual(context.orchestrator_body(CLI, "/nonexistent/SKILL.md"), "")

    def test_custom_skill_without_frontmatter(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "SKILL.md"
            p.write_text("\n  use {{HERDR_AGENT}} now \n", encoding="utf-8")
            self.assertEqual(context.orchestrator_body(PLAIN_CLI, p), f"use {PLAIN_CLI} now")


class HerdrSectionTest(unittest.TestCase):
    def test_contents(self):
        text = context.herdr_section(CLI)
        self.assertTrue(text.startswith("# Herdr sub-agents"))
        self.assertIn(QUOTED + " run <role>", text)
        self.assertIn(QUOTED + " run explore --model <m> --prompt-file <file>", text)
        self.assertIn(QUOTED + " run plan --delegate --model opus --prompt-file <file>", text)
        self.assertIn("run_in_background: true", text)
        self.assertIn("folder-trust", text)
        self.assertIn("does not violate plan mode", text)
        self.assertIsNone(FORBIDDEN.search(text))

    def test_plan_mode_section_in_herdr_section(self):
        self.assertIn(context.plan_mode_section(CLI), context.herdr_section(CLI))
        self.assertIn(context.plan_mode_section(CLI, False), context.herdr_section(CLI, planner=False))
        self.assertIn("--kind planner --task <slug> --model opus --effort high", context.plan_mode_section(CLI))
        self.assertNotIn("planner-orchestrator", context.plan_mode_section(CLI, False))


LONG_CLI = "/Users/someone-longer/.claude/plugins/cache/herdr-agents/herdr-agents/0.2.1/skills/herdr-agent/bin/herdr-agent"
ENVS = ({}, {"HERDR_ENV": "1"}, {"CLAUDE_ORCHESTRATOR": "off"}, {"CLAUDE_ORCHESTRATOR": "off", "HERDR_ENV": "1"},
        {"CLAUDE_ORCHESTRATOR": "on", "HERDR_ENV": "0"})


class ContextSizeTest(unittest.TestCase):
    def test_long_cli_path_fixture(self):
        self.assertEqual(len(LONG_CLI), 110)

    def test_under_budget_and_inline_limit(self):
        self.assertLess(len(context.build_context(env={"HERDR_ENV": "1"}, cli_path=LONG_CLI)), context.CONTEXT_BUDGET)
        for env in ENVS:
            with self.subTest(env=env):
                text = context.build_context(env=env, cli_path=LONG_CLI)
                self.assertLess(len(text), context.CONTEXT_BUDGET)
                self.assertLess(len(text), context.INLINE_LIMIT)

    def test_routing_and_plan_mode_in_preview(self):
        text = context.build_context(env={"HERDR_ENV": "1"}, cli_path=LONG_CLI)
        preview = text[:context.PREVIEW_CHARS]
        self.assertLess(text.index("## Routing"), context.PREVIEW_CHARS)
        self.assertLess(text.index("## Plan mode"), context.PREVIEW_CHARS)
        plan_end = text.index("\n## ", text.index("## Plan mode") + 1)
        self.assertLess(plan_end, context.PREVIEW_CHARS)
        for needle in ("Research, never a plain explore", "Planner", "ExitPlanMode", "shift+tab",
                       context.PLAN_APPROVED_LINE, "| Review |"):
            self.assertIn(needle, preview)

    def test_core_keeps_safety_rules(self):
        text = context.build_context(env={"HERDR_ENV": "1"}, cli_path=LONG_CLI)
        for needle in ("never do task work yourself", "Never approve an agent's permission or folder-trust dialog",
                       "Never re-ask the user", "Code changes go only through the Implementer", "--kind worker",
                       "Agent tool is blocked", "folder-trust dialog"):
            self.assertIn(needle, text)

    def test_reference_sections_still_in_skill(self):
        text = (REPO / "skills" / "orchestrator" / "SKILL.md").read_text(encoding="utf-8")
        reference = text[text.index("\n## Reference\n"):]
        for heading in ("### What you do yourself", "### Transport", "### Artifacts", "### Plan mode details",
                        "### Model and effort", "### Decomposition", "### Prompt contract", "### Context hygiene",
                        "### Agents and dialogs", "### Opt-out"):
            self.assertIn(heading, reference)

    def test_oversized_skill_is_cut_at_a_section_with_pointer(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "SKILL.md"
            sections = [f"## Part {i}\n\n" + ("x" * 900) for i in range(12)]
            p.write_text("# Big\n\n" + "\n\n".join(sections), encoding="utf-8")
            text = context.build_context(env={"HERDR_ENV": "1"}, cli_path=LONG_CLI, skill_path=p)
            self.assertLessEqual(len(text), context.CONTEXT_BUDGET)
            self.assertTrue(text.endswith(f"Full rules: {p.resolve()}"))
            self.assertIn("## Part 0", text)
            self.assertNotIn("## Part 11", text)


class BuildContextTest(unittest.TestCase):
    def build(self, **env):
        return context.build_context(env=env, cli_path=CLI)

    def test_matrix(self):
        body = context.orchestrator_body(CLI)
        section = context.herdr_brief(CLI)
        self.assertEqual(self.build(), body)
        self.assertEqual(self.build(HERDR_ENV="1"), body + "\n\n" + section)
        for off in ("off", "0", "false", "no", "OFF"):
            self.assertEqual(self.build(CLAUDE_ORCHESTRATOR=off, HERDR_ENV="1"),
                             context.herdr_section(CLI, planner=False))
            self.assertEqual(self.build(CLAUDE_ORCHESTRATOR=off), "")
        self.assertEqual(self.build(CLAUDE_ORCHESTRATOR="on", HERDR_ENV="0"), body)
        self.assertEqual(self.build(CLAUDE_ORCHESTRATOR="", HERDR_ENV="1"), body + "\n\n" + section)

    def test_no_placeholder_left(self):
        self.assertNotIn("{{HERDR_AGENT}}", self.build(HERDR_ENV="1"))

    def test_missing_skill_file_keeps_herdr_section(self):
        text = context.build_context(env={"HERDR_ENV": "1"}, cli_path=CLI, skill_path="/nonexistent/SKILL.md")
        self.assertEqual(text, context.herdr_section(CLI))

    def test_default_cli_path_from_core(self):
        saved = core.CLI_PATH
        try:
            core.CLI_PATH = PLAIN_CLI
            self.assertIn(f"`{PLAIN_CLI}`", context.build_context(env={"HERDR_ENV": "1"}))
            core.CLI_PATH = ""
            fallback = str(REPO / "skills" / "herdr-agent" / "bin" / "herdr-agent")
            self.assertEqual(context.default_cli_path(), fallback)
        finally:
            core.CLI_PATH = saved


class KindContextBashGuardTest(unittest.TestCase):
    def ctx(self, kind):
        return context.kind_context(kind, env={"HERDR_ARTIFACTS_DIR": "/tmp/a"}, cli=CLI)

    def test_guarded_kinds_get_bash_rule(self):
        from herdragent import policy
        for kind in policy.BASH_GUARDED_KINDS:
            with self.subTest(kind=kind):
                text = self.ctx(kind)
                self.assertIn("Bash and Monitor may run only read-only commands", text)
                self.assertNotIn("Never write files through Bash", text)

    def test_unguarded_orchestrators_keep_old_text(self):
        for kind in ("verify", "reproducer"):
            with self.subTest(kind=kind):
                text = self.ctx(kind)
                self.assertIn("Never write files through Bash", text)
                self.assertNotIn("Bash and Monitor may run only", text)

    def test_every_orchestrator_shows_the_html_page(self):
        from herdragent import policy
        for kind in policy.ORCHESTRATOR_KINDS:
            with self.subTest(kind=kind):
                text = self.ctx(kind)
                self.assertIn("show the user the page's absolute path", text)
                self.assertIn("pass the `.md` path to `done`", text)

    def test_implementer_names_write_scope(self):
        self.assertIn("`prompts/` and `implementation-<n>.md`", self.ctx("implementer"))
        self.assertNotIn("`prompts/` and `implementation-<n>.md`", self.ctx("planner"))

    def test_every_kind_fits_budget(self):
        from herdragent import policy
        for kind in policy.ORCHESTRATOR_KINDS:
            with self.subTest(kind=kind):
                self.assertLessEqual(len(self.ctx(kind)), context.CONTEXT_BUDGET)


class AutonomyContextTest(unittest.TestCase):
    ENV = {"HERDR_ENV": "1"}

    def test_interactive_main_unchanged(self):
        base = context.build_context(env=self.ENV, cli_path=LONG_CLI)
        for mode in (None, "interactive", "turbo"):
            with self.subTest(mode=mode):
                self.assertEqual(context.build_context(env=self.ENV, cli_path=LONG_CLI, autonomy=mode), base)
        self.assertNotIn("Task autonomy", base)

    def test_main_block_outside_budget_with_full_skill(self):
        from herdragent import autonomy
        base = context.build_context(env=self.ENV, cli_path=LONG_CLI)
        for mode in ("auto", "full-auto"):
            with self.subTest(mode=mode):
                text = context.build_context(env=self.ENV, cli_path=LONG_CLI, autonomy=mode)
                rules = autonomy.kind_rules("", mode)
                self.assertEqual(text, base + "\n\n" + rules)
                self.assertTrue(text.endswith(rules))
                self.assertIn(f"Task autonomy ({mode})", text)

    def test_main_block_survives_oversized_skill(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "SKILL.md"
            p.write_text("# Big\n\n" + "\n\n".join(f"## Part {i}\n\n" + "x" * 900 for i in range(12)),
                         encoding="utf-8")
            text = context.build_context(env=self.ENV, cli_path=LONG_CLI, skill_path=p, autonomy="auto")
            self.assertIn(f"Full rules: {p.resolve()}", text)
            from herdragent import autonomy
            self.assertTrue(text.endswith("\n\n" + autonomy.kind_rules("", "auto")))

    def test_main_block_without_orchestrator_body(self):
        text = context.build_context(env={"CLAUDE_ORCHESTRATOR": "off"}, cli_path=CLI, autonomy="auto")
        self.assertTrue(text.startswith("Task autonomy (auto)"))

    def test_kind_context(self):
        from herdragent import autonomy, policy
        env = {"HERDR_ARTIFACTS_DIR": "/tmp/a"}
        for kind in policy.ORCHESTRATOR_KINDS:
            base = context.kind_context(kind, env=env, cli=CLI)
            self.assertEqual(context.kind_context(kind, env=env, cli=CLI, autonomy="interactive"), base)
            self.assertNotIn("Task autonomy", base)
            for mode in ("auto", "full-auto"):
                with self.subTest(kind=kind, mode=mode):
                    text = context.kind_context(kind, env=env, cli=CLI, autonomy=mode)
                    self.assertEqual(text, base + "\n\n" + autonomy.kind_rules(kind, mode))
        self.assertEqual(context.kind_context("writer", env=env, cli=CLI, autonomy="auto"), "")


if __name__ == "__main__":
    unittest.main()
