import re
import shlex
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import test_skill_commands as skill_commands  # noqa: E402
from _base import LIB, REPO, CLI, IsolatedTestCase  # noqa: E402
from _t1base import T1TestCase  # noqa: E402

sys.path.insert(0, str(LIB))
from herdragent import policy  # noqa: E402

AGENT = REPO / "agents" / "review-orchestrator.md"
ORCHESTRATOR_SKILL = REPO / "skills" / "orchestrator" / "SKILL.md"
SUBCOMMANDS = ("serve", "url", "stop")
FLAG = re.compile(r"(?<![\w-])--[a-z][a-z-]*")
REQUIRED_FLAGS = {"serve": {"--repo", "--out"}, "url": {"--out"}, "stop": {"--out"}}

FIX_TASKS = """# Review fixes 1

## Context
From /abs/task/review-1.md and /abs/task/review-1.json.

## Tasks

### T1 Rename helper
- **Repo:** /abs/repo
- **Files:** pkg/a.py
- **Depends on:** —
- **Model/effort:** sonnet medium
- **Steps:**
  1. In `pkg/a.py` replace lines 10..12 with exactly:
     ```
     def renamed():
         return 1
     ```
- **Acceptance:** the helper is called `renamed`.
- **Source finding:** C1: rename helper

### T2 Handle empty input
- **Repo:** /abs/repo
- **Files:** pkg/b.py
- **Depends on:** T1
- **Model/effort:** sonnet medium
- **Steps:** return early when the list is empty.
- **Acceptance:** empty input does not raise.
- **Source finding:** C2: empty input

## Verification
Run the tests.
"""


def review_commands(text):
    return [c for c in skill_commands.commands(text) if c.split()[1:2] == ["review"]]


def done_commands(text):
    return [c for c in skill_commands.commands(text) if c.split()[1:2] == ["done"]]


def flags_by_subcommand(text):
    found = {sub: set() for sub in SUBCOMMANDS}
    for command in review_commands(text):
        parts = command.split()
        sub = parts[2] if len(parts) > 2 else ""
        if sub in found:
            found[sub] |= set(FLAG.findall(command))
    return found


def check_agent_flags(text, help_by_sub):
    problems = []
    found = flags_by_subcommand(text)
    for sub in SUBCOMMANDS:
        if not found[sub]:
            problems.append(f"agent text has no `review {sub}` command")
            continue
        for flag in sorted(found[sub]):
            if flag not in help_by_sub[sub]:
                problems.append(f"review {sub}: {flag} is not in `review {sub} --help`")
        for flag in sorted(REQUIRED_FLAGS[sub] - found[sub]):
            problems.append(f"review {sub}: agent text does not pass {flag}")
    return problems


class AgentTextContractTest(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.text = AGENT.read_text(encoding="utf-8")
        self.adir = self.root / "repo" / ".agent-session" / "s1" / "task"
        self.adir.mkdir(parents=True)
        self.henv = self.herdr_env(HERDR_AGENT=str(CLI), HERDR_ARTIFACTS_DIR=str(self.adir))

    def help_by_sub(self):
        out = {}
        for sub in SUBCOMMANDS:
            r = self.run_cli("review", sub, "--help", env=self.henv)
            self.assertEqual(r.returncode, 0, r.stderr)
            out[sub] = r.stdout
        return out

    def allowed(self, command, mode="default"):
        command = command.replace("--repo /abs/repo", f"--repo {self.root / 'repo'}")
        payload = {"tool_name": "Bash", "permission_mode": mode, "cwd": str(self.root / "repo"),
                   "tool_input": {"command": command}}
        from herdragent.hooks import pre_tool
        return pre_tool.bash_allowed(payload, self.henv)

    def test_agent_flags_are_accepted_by_the_cli(self):
        self.assertEqual(check_agent_flags(self.text, self.help_by_sub()), [])

    def test_check_reports_result_instead_of_out(self):
        broken = self.text.replace("--out", "--result")
        problems = check_agent_flags(broken, self.help_by_sub())
        self.assertTrue(any("--result" in p for p in problems), problems)
        self.assertTrue(any("does not pass --out" in p for p in problems), problems)

    def test_check_reports_a_missing_subcommand(self):
        broken = self.text.replace("review stop", "review halt")
        self.assertTrue(any("no `review stop`" in p for p in check_agent_flags(broken, self.help_by_sub())))

    def test_agent_mentions_the_cli_markers_and_exit_codes(self):
        flat = " ".join(self.text.split())
        for needle in ("url:", "warning:", "review: submitted", "review: empty diff", "review: stopped",
                       "review stop --out", "review url --out", "review serve", "run_in_background"):
            with self.subTest(needle=needle):
                self.assertIn(needle, flat)
        self.assertRegex(flat, r"`3`[^.]*empty diff")
        self.assertRegex(flat, r"`4`[^.]*stopped")
        self.assertRegex(flat, r"`0`[^.]*submitted")

    def test_serve_command_is_blocking_in_background_and_url_in_foreground(self):
        serve = next(c for c in review_commands(self.text) if c.split()[2] == "serve")
        url = next(c for c in review_commands(self.text) if c.split()[2] == "url")
        self.assertIn("--out", serve)
        self.assertNotIn("--wait", serve)
        self.assertIn("--out", url)

    def test_review_commands_pass_the_pre_tool_hook(self):
        commands = review_commands(self.text)
        self.assertGreaterEqual(len(commands), 3)
        for raw in commands:
            command = skill_commands.concretize(raw)
            with self.subTest(command=raw):
                self.assertTrue(self.allowed(command), command)

    def test_every_documented_command_of_the_agent_is_allowed(self):
        commands = skill_commands.commands(self.text)
        self.assertGreater(len(commands), 6)
        for raw in commands:
            with self.subTest(command=raw):
                self.assertTrue(self.allowed(skill_commands.concretize(raw)), raw)

    def test_review_serve_is_not_allowed_in_plan_mode(self):
        for sub in SUBCOMMANDS:
            with self.subTest(sub=sub):
                command = f"$HERDR_AGENT review {sub} --out \"$HERDR_ARTIFACTS_DIR/review-1.json\""
                if sub == "serve":
                    command += " --repo /abs/repo"
                self.assertTrue(self.allowed(command))
                self.assertFalse(self.allowed(command, mode="plan"))

    def test_done_lines_use_only_review_statuses(self):
        lines = done_commands(self.text)
        self.assertGreaterEqual(len(lines), 4)
        statuses = set()
        for line in lines:
            status = shlex.split(line)[shlex.split(line).index("--status") + 1]
            statuses.add(status)
            with self.subTest(line=line):
                self.assertIn(status, policy.DONE_STATUSES["review"])
        self.assertEqual(statuses, set(policy.DONE_STATUSES["review"]))

    def test_done_path_names_match_the_artifacts_table(self):
        skill = ORCHESTRATOR_SKILL.read_text(encoding="utf-8")
        row = next(line for line in skill.splitlines() if line.startswith("| Review |"))
        for line in done_commands(self.text):
            argv = shlex.split(line)
            result_file = argv[argv.index("--result-file") + 1]
            pairs = [argv[i + 1].split("=", 1) for i, a in enumerate(argv) if a == "--path"]
            with self.subTest(line=line):
                self.assertIn(Path(result_file).name, row)
                for name, value in pairs:
                    self.assertIn(Path(value).name, row)
                    self.assertEqual(name, {"review-<n>.md": "review", "review-<n>.json": "review_json"}[Path(value).name])

    def test_done_lines_pass_the_pre_tool_hook(self):
        for raw in done_commands(self.text):
            with self.subTest(line=raw):
                self.assertTrue(self.allowed(skill_commands.concretize(raw)), raw)


class FixTasksDoneContractTest(T1TestCase):
    def test_fix_tasks_per_d12_pass_done(self):
        aid = self.spawn("review", "--kind", "review")
        review_md = self.write_file("review-1.md", "# Review 1: x\n")
        review_json = self.write_file("review-1.json", "{}\n")
        good = self.write_file("fix-tasks-1.md", FIX_TASKS)
        r = self.done(aid, "fixes_needed", good, f"review={review_md}", f"review_json={review_json}")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_fix_tasks_without_source_finding_are_rejected(self):
        aid = self.spawn("review", "--kind", "review")
        review_md = self.write_file("review-1.md", "# Review 1: x\n")
        review_json = self.write_file("review-1.json", "{}\n")
        stripped = re.sub(r"- \*\*Source finding:\*\*[^\n]*\n", "", FIX_TASKS)
        self.assertNotIn("Source finding", stripped)
        bad = self.write_file("fix-tasks-1.md", stripped)
        r = self.done(aid, "fixes_needed", bad, f"review={review_md}", f"review_json={review_json}")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("Source finding", r.stderr)
        self.assertFalse((self.agent_root / aid / "done.json").exists())

    def test_every_agent_done_line_is_accepted_for_its_status(self):
        text = AGENT.read_text(encoding="utf-8")
        for line in done_commands(text):
            argv = shlex.split(line)
            status = argv[argv.index("--status") + 1]
            with self.subTest(status=status):
                aid = self.spawn("review", "--kind", "review")
                review_md = self.write_file(f"review-{status}.md", "# Review\n")
                review_json = self.write_file(f"review-{status}.json", "{}\n")
                result = self.write_file("fix-tasks-9.md", FIX_TASKS) if status == "fixes_needed" else review_md
                paths = []
                for i, a in enumerate(argv):
                    if a == "--path":
                        name = argv[i + 1].split("=", 1)[0]
                        paths.append(f"{name}={review_md if name == 'review' else review_json}")
                r = self.done(aid, status, result, *paths)
                self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
