import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import LIB, REPO  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent import policy  # noqa: E402

AGENTS = REPO / "agents"
ORCHESTRATOR_SKILL = REPO / "skills" / "orchestrator" / "SKILL.md"
HERDR_SKILL = REPO / "skills" / "herdr-agent" / "SKILL.md"


def frontmatter(text):
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not m:
        return None, text
    fields = {}
    for line in m.group(1).splitlines():
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields, text[m.end():]


class AgentDefinitionsTest(unittest.TestCase):
    def test_one_file_per_orchestrator_kind(self):
        names = sorted(p.stem for p in AGENTS.glob("*.md"))
        self.assertEqual(names, sorted(policy.AGENT_KINDS))
        self.assertEqual(sorted(policy.AGENT_KINDS.values()), sorted(policy.ORCHESTRATOR_KINDS))

    def test_frontmatter_and_contract(self):
        for name, kind in policy.AGENT_KINDS.items():
            with self.subTest(agent=name):
                fields, body = frontmatter((AGENTS / f"{name}.md").read_text(encoding="utf-8"))
                self.assertIsNotNone(fields)
                self.assertEqual(fields.get("name"), name)
                self.assertTrue(fields.get("description"))
                self.assertIn(fields.get("model"), ("haiku", "sonnet", "opus"))
                self.assertIn(fields.get("effort"), ("low", "medium", "high"))
                disallowed = {t.strip() for t in fields.get("disallowedTools", "").split(",")}
                self.assertTrue({"Edit", "NotebookEdit"} <= disallowed)
                self.assertNotIn("MultiEdit", disallowed)
                self.assertNotIn("Write", disallowed)
                self.assertIn(f"(kind `{kind}`)", body)
                self.assertIn('"$HERDR_AGENT" done --status', body)
                self.assertIn("$HERDR_ARTIFACTS_DIR", body)
                self.assertIn("in the user's language", body)
                self.assertNotIn("Ukrainian", body)
                self.assertIn("AskUserQuestion", body)
                self.assertIn("agent-report note decision", body)
                self.assertIn("Never approve a sub-agent's permission", body)
                for status in policy.done_statuses(kind):
                    self.assertRegex(body, rf"--status [^\n]*\b{status}\b")

    def test_task_autonomy_section_in_every_asking_orchestrator(self):
        for name, kind in policy.AGENT_KINDS.items():
            with self.subTest(agent=name):
                body = (AGENTS / f"{name}.md").read_text(encoding="utf-8")
                if "AskUserQuestion" not in body:
                    continue
                self.assertEqual(body.count("\n## Task autonomy\n"), 1)
                section = body[body.index("\n## Task autonomy\n"):]
                self.assertIn("`Task autonomy (auto)`", section)
                self.assertIn("`Task autonomy (full-auto)`", section)
                self.assertIn("(`interactive`) follow this file exactly as written", section)
                self.assertIn("exit 3", section.lower())
                self.assertIn("In auto modes the agent-worktree hooks deny or answer the prompts they can", body)

    def test_task_autonomy_matches_kind_rules(self):
        cases = {
            "planner-orchestrator": ("Approved by: planner (full-auto)", "Critic", "## Open questions"),
            "design-orchestrator": ("done --status approved", "readonly"),
            "verify-orchestrator": ("**without** `--max-failed`", "full-auto: attempt", "UNVERIFIED",
                                    "Never allow it yourself", "browser QA downgraded: no saved auth (autonomy)"),
            "implementer-orchestrator": ("`needs_plan` at once", "`failed`", "agent-report note assumption"),
            "test-strategy-orchestrator": ("propose a setup task",),
            "reproducer-orchestrator": ("`cannot_reproduce`",),
        }
        for name, needles in cases.items():
            with self.subTest(agent=name):
                body = (AGENTS / f"{name}.md").read_text(encoding="utf-8")
                section = body[body.index("\n## Task autonomy\n"):]
                for needle in needles:
                    self.assertIn(needle, section)

    def test_launches_only_allowed_kinds(self):
        for name, kind in policy.AGENT_KINDS.items():
            with self.subTest(agent=name):
                body = (AGENTS / f"{name}.md").read_text(encoding="utf-8")
                launched = set(re.findall(r"run [^\n`]*--kind ([a-z][a-z-]*)", body))
                self.assertTrue(launched)
                self.assertLessEqual(launched, set(policy.allowed_children(kind)))

    def test_triage_is_cheap(self):
        fields, _ = frontmatter((AGENTS / "triage-researcher.md").read_text(encoding="utf-8"))
        self.assertEqual((fields["model"], fields["effort"]), ("sonnet", "medium"))

    def test_verify_runs_loop_without_attempt_limit(self):
        body = (AGENTS / "verify-orchestrator.md").read_text(encoding="utf-8")
        for needle in ("--max-failed 0", "--mockups", "decide accept", "досить", "fix-tasks-<n>.md",
                       "--path verify="):
            self.assertIn(needle, body)

    def test_reproducer_writes_reproduction_and_runs_verifiers(self):
        body = (AGENTS / "reproducer-orchestrator.md").read_text(encoding="utf-8")
        for needle in ("reproduction/<slug>.md", "--kind verifier", "--path reproduction=", "reproduced",
                       "not_reproduced", "cannot_reproduce"):
            self.assertIn(needle, body)

    def test_planner_returns_plan_and_mockups(self):
        body = (AGENTS / "planner-orchestrator.md").read_text(encoding="utf-8")
        self.assertIn("--path plan=", body)
        self.assertIn("--path mockups=", body)
        self.assertIn("vault guardrails", body)
        self.assertIn("--kind test-strategy", body)
        self.assertIn("test-strategy-<n>.md", body)

    def test_implementer_runs_test_review_only_when_tests_were_written(self):
        body = (AGENTS / "implementer-orchestrator.md").read_text(encoding="utf-8")
        for needle in ("--kind test-review", "test-review-<n>.md", "## Tests", "## Test review",
                       "**Limit: at most 3 test-review rounds per run, then ask the user.**",
                       "**No tests written: skip the review**", "skipped (no tests written)",
                       "the user chose `failed` after 3 test-review rounds"):
            self.assertIn(needle, body)

    def test_implementer_decides_about_test_review_and_verify(self):
        body = (AGENTS / "implementer-orchestrator.md").read_text(encoding="utf-8")
        start = body.index("\n## Test Review and Verify: are they needed?\n")
        section = " ".join(body[start:body.index("\n## Test review\n")].split())
        for needle in ("**The default is to run both; any doubt means run.**", "`git status` and `git diff`",
                       "untracked files", "Do not decide from the writers' reports",
                       "**Verify** is required by default", "only when every change of the run is one of",
                       "finish with `done_no_verify`", "When Verify is skipped, the Test Review is skipped too"):
            self.assertIn(needle, section)
        always = section[section.index("Verify is always required"):section.index("**Test Review** is required")]
        for needle in ("program logic", "dependencies", "`scripts`", "`exports`", "configuration", "CI", "build files",
                       "database migrations", "`agents/`, `skills/`, `prompts/`",
                       "`fix-tasks-<n>.md` from Verify", "a task is unfinished, or you are not sure"):
            self.assertIn(needle, always)
        self.assertIn("make both decisions from", body)
        self.assertGreaterEqual(body.count("skipped (test edits do not change what is tested)"), 2)
        report = body[body.index("# Implementation <n>"):]
        self.assertIn("## Verification\n   - required — <reason> | skipped — <reason>", report)

    def test_verify_finishes_when_no_repo_has_a_loop(self):
        body = " ".join((AGENTS / "verify-orchestrator.md").read_text(encoding="utf-8").split())
        for needle in ("`begin` prints `SKIP` or `NOTHING`: that repo needs no loop", "go on with the other repos",
                       "When no repo has a loop, write `verify-<n>.md` and finish with `passed`",
                       "without baseline, brief or retro"):
            self.assertIn(needle, body)
        self.assertNotIn("after every Implementer run", body)

    def test_test_strategy_proposes_only_warranted_tests(self):
        body = (AGENTS / "test-strategy-orchestrator.md").read_text(encoding="utf-8")
        for needle in ("test-strategy-<n>.md", "--path test_strategy=", "proposed", "not_needed",
                       "--kind readonly", "Why not unit", "Not covered"):
            self.assertIn(needle, body)

    def test_test_review_is_static_and_traceable(self):
        body = (AGENTS / "test-review-orchestrator.md").read_text(encoding="utf-8")
        for needle in ("test-review-<n>.md", "--path test_review=", "passed", "issues_found",
                       "Traceability", "blocking"):
            self.assertIn(needle, body)
        self.assertNotIn("--kind verifier", body)
        self.assertNotIn("--kind writer", body)


class OrchestratorRoutingTest(unittest.TestCase):
    def setUp(self):
        self.text = ORCHESTRATOR_SKILL.read_text(encoding="utf-8")

    def test_table_matches_policy(self):
        for name, kind in policy.AGENT_KINDS.items():
            if not policy.may_spawn(policy.MAIN, kind):
                continue
            with self.subTest(agent=name):
                row = next(line for line in self.text.splitlines() if f"| `{name}` |" in line)
                self.assertIn(f"| `{kind}` |", row)
                for status in policy.done_statuses(kind):
                    self.assertIn(f"`{status}`", row)

    def test_routing_rules(self):
        for needle in ("plan mode is on | Planner", "сплануй", "просто зміни", "Triage", "Research",
                       "fixes_needed", "needs_plan", "досить", "run_in_background: true", "--task <slug>",
                       "Never re-ask the user", "ExitPlanMode", "`5`", "`7`"):
            self.assertIn(needle, self.text)

    def test_done_no_verify_does_not_route_to_verify(self):
        routing = self.text[self.text.index("## Routing"):self.text.index("## Plan mode")]
        rows = [line for line in routing.splitlines() if "`done_no_verify`" in line]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].endswith("| tell the user |"), rows[0])
        verify_row = next(line for line in routing.splitlines() if "| Verify with" in line)
        self.assertTrue(verify_row.startswith("| Implementer `done` or `failed` |"), verify_row)
        rules = self.text[self.text.index("\n## Rules\n"):self.text.index("\n## Auto modes\n")]
        rules = " ".join(rules.split())
        for needle in ("On `done_no_verify` do not start Verify, also after Review fixes", "run the skip command it prints",
                       '"implementer: small change, no verification needed"',
                       "Exception: when an earlier Implementer run with another status has no Verify result `passed` or "
                       "`declined` yet, start Verify instead, with both reports and any previous `verify-<n>.md`."):
            self.assertIn(needle, rules)

    def test_review_routing_and_cycle(self):
        text = self.text
        plan_mode = text.index("## Plan mode")
        row = next(line for line in text.splitlines() if "рев'ю" in line and line.startswith("|"))
        self.assertTrue(row.rstrip().endswith("| Review |"), row)
        self.assertLess(text.index(row), plan_mode)
        self.assertIn("Verify/Review `fixes_needed`", text)
        self.assertIn("Review starts only when the user asks for a code review, never by itself after Verify", text)
        self.assertIn("`needs_plan`: Planner\n  with `review-<n>.md`", text)
        cycle = text[text.index("- Review (only on the user's request)"):]
        cycle = cycle[:cycle.index("\n- Reproducer:")]
        cycle = " ".join(cycle.split())
        for needle in ("`fixes_needed` start a new Implementer with `fix-tasks-<n>.md`", "first-check Verify",
                       "`review-<n>.md`", "no earlier `verify-<n>.md`", "Verify must run unless the Implementer returned `done_no_verify`",
                       "`needs_plan` start the Planner with `review-<n>.md`"):
            self.assertIn(needle, cycle)


class SharedPluginTextTest(unittest.TestCase):
    CYRILLIC = re.compile("[\u0400-\u04ff]")

    def test_plan_exit_line_matches_context(self):
        from herdragent import context
        self.assertEqual(context.PLAN_APPROVED_LINE, "The plan was approved in the planner's tab: <plan path>")
        self.assertIn(f"`{context.PLAN_APPROVED_LINE}`", ORCHESTRATOR_SKILL.read_text(encoding="utf-8"))
        self.assertIn(context.PLAN_APPROVED_LINE, context.plan_mode_section("/x/herdr-agent"))

    def test_no_cyrillic_in_plugin_code(self):
        for path in sorted(LIB.rglob("*.py")):
            with self.subTest(path=path.name):
                self.assertIsNone(self.CYRILLIC.search(path.read_text(encoding="utf-8")))

    def test_cyrillic_in_docs_only_as_examples_of_user_words(self):
        for path in [ORCHESTRATOR_SKILL, HERDR_SKILL, *sorted((REPO / "agents").glob("*.md"))]:
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if self.CYRILLIC.search(line):
                    with self.subTest(path=path.name, line=n):
                        self.assertRegex(line, r"e\.g\. \"[^\"]*[\u0400-\u04ff]")


class HerdrSkillDocumentsT1Test(unittest.TestCase):
    def test_html_pages_are_never_the_agents_job(self):
        for path in (REPO / "agents").glob("*.md"):
            with self.subTest(path=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertNotRegex(text, r"(?:herdr-agent|\$\{?(?:HERDR_AGENT|HA)\}?|\{\{HERDR_AGENT\}\})[\"']? render\b")
                self.assertNotRegex(text, r"(?i)\bwrite\b[^.\n]*\.html`")
        for name, page in (("planner-orchestrator", "plan.html"), ("review-orchestrator", "review-<n>.html"),
                           ("verify-orchestrator", "`html:` line")):
            self.assertIn(page, (REPO / "agents" / f"{name}.md").read_text(encoding="utf-8"))

    def test_new_cli_surface(self):
        text = HERDR_SKILL.read_text(encoding="utf-8")
        for needle in ("--kind KIND", "--interactive", "--focus auto|always|never", "$HA done --status",
                       "$HA artifacts", "--task SLUG", "--orphans", "--artifacts", "HERDR_ARTIFACTS_DIR",
                       "HERDR_AGENT_KIND", "HERDR_AGENTS_POLICY=legacy", "run_in_background: true",
                       "planner may not launch planner"):
            self.assertIn(needle, text)
        for kind in policy.ALL_KINDS:
            if kind != policy.VAULT:
                self.assertIn(f"`{kind}`", text)


if __name__ == "__main__":
    unittest.main()
