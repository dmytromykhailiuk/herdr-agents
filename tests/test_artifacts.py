import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

from _base import LIB, REPO, IsolatedTestCase

sys.path.insert(0, str(LIB))

from herdragent import artifacts, core  # noqa: E402

VALID_PLAN = """# Add a cache

## Context
Why.

## Decisions
| # | Decision | Why |

## Mockups
- /abs/mockups/a.html

## Tasks

### T1 Cache layer
- **Repo:** /abs/repo
- **Files:** a.py
- **Depends on:** —
- **Model/effort:** sonnet medium
- **Steps:**
  1. do it
- **Acceptance:**
  - works

### T2
Repo: /abs/repo
**Files**: b.py
- Depends on: T1
- Model/effort: haiku low
- Steps: one
- Acceptance: ok

## Verification
Run tests.

## Risks
- none

## Open questions
- none
"""

VALID_FIX = """# Fixes 1

## Context
Verify run r1 failed.

## Tasks

### T1
- **Repo:** /abs/repo
- **Files:** a.py
- **Depends on:** —
- **Model/effort:** sonnet medium
- **Steps:** fix
- **Acceptance:** test passes
- **Source finding:** F1 null deref

## Verification
Re-run.
"""


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True)


class PathsTest(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "repo"
        (self.repo / "sub").mkdir(parents=True)
        git("init", "-q", cwd=self.repo)
        self.exclude = self.repo / ".git" / "info" / "exclude"

    def test_root_dir_uses_git_toplevel(self):
        self.assertEqual(artifacts.root_dir(self.repo / "sub", "sid-1"),
                         self.repo / ".agent-session" / "sid-1")

    def test_root_dir_outside_git_uses_cwd(self):
        plain = self.root / "plain"
        plain.mkdir()
        self.assertEqual(artifacts.root_dir(plain, "s"), plain / ".agent-session" / "s")

    def test_root_dir_rejects_unsafe_session_id(self):
        for bad in ("", "..", "a/b", "../x", ".hidden"):
            with self.assertRaises(core.CliError) as cm:
                artifacts.root_dir(self.repo, bad)
            self.assertEqual(cm.exception.code, core.EXIT_USAGE)

    def test_slugify(self):
        self.assertEqual(artifacts.slugify("Add Cache: v2!"), "add-cache-v2")
        self.assertEqual(artifacts.slugify("../.."), "task")
        self.assertEqual(artifacts.slugify("Ж"), "task")
        self.assertLessEqual(len(artifacts.slugify("x" * 200)), 60)

    def test_task_dir_creates_and_excludes(self):
        d = artifacts.task_dir("My Task", cwd=self.repo / "sub", root_session_id="sid-1")
        self.assertEqual(d, self.repo / ".agent-session" / "sid-1" / "my-task")
        self.assertTrue(d.is_dir())
        self.assertIn(".agent-session/", self.exclude.read_text(encoding="utf-8").splitlines())
        (d / "plan.md").write_text("x", encoding="utf-8")
        st = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=str(self.repo),
                            capture_output=True, text=True, check=True)
        self.assertEqual(st.stdout, "")

    def test_task_dir_reads_root_session_from_env(self):
        d = artifacts.task_dir("t", cwd=self.repo, env={"HERDR_ROOT_SESSION_ID": "root", "CLAUDE_CODE_SESSION_ID": "own"},
                               create=False)
        self.assertEqual(d, self.repo / ".agent-session" / "root" / "t")
        self.assertFalse(d.exists())
        d2 = artifacts.task_dir("t", cwd=self.repo, env={"CLAUDE_CODE_SESSION_ID": "own"}, create=False)
        self.assertEqual(d2.parent.name, "own")
        with self.assertRaises(core.CliError):
            artifacts.task_dir("t", cwd=self.repo, env={}, create=False)

    def test_ensure_excluded_is_idempotent(self):
        self.exclude.write_text("*.log", encoding="utf-8")
        self.assertTrue(artifacts.ensure_excluded(self.repo))
        self.assertFalse(artifacts.ensure_excluded(self.repo / "sub"))
        self.assertEqual(self.exclude.read_text(encoding="utf-8"), "*.log\n.agent-session/\n")

    def test_ensure_excluded_accepts_existing_variants(self):
        self.exclude.write_text("/.agent-session\n", encoding="utf-8")
        self.assertFalse(artifacts.ensure_excluded(self.repo))
        self.assertEqual(self.exclude.read_text(encoding="utf-8"), "/.agent-session\n")

    def test_ensure_excluded_creates_missing_file(self):
        if self.exclude.exists():
            self.exclude.unlink()
        self.assertTrue(artifacts.ensure_excluded(self.repo))
        self.assertEqual(self.exclude.read_text(encoding="utf-8"), ".agent-session/\n")

    def test_ensure_excluded_outside_git(self):
        plain = self.root / "plain"
        plain.mkdir()
        self.assertFalse(artifacts.ensure_excluded(plain))

    def test_ensure_excluded_in_linked_worktree_uses_common_dir(self):
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "i", cwd=self.repo)
        wt = self.root / "wt"
        git("worktree", "add", "-q", str(wt), cwd=self.repo)
        self.assertTrue(artifacts.ensure_excluded(wt))
        self.assertIn(".agent-session/", self.exclude.read_text(encoding="utf-8"))
        self.assertEqual(artifacts.root_dir(wt, "s"), self.repo / ".agent-session" / "s")

    def test_base_dir_of_linked_worktree_is_the_main_checkout(self):
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "i", cwd=self.repo)
        wt = self.root / "wt"
        git("worktree", "add", "-q", str(wt), cwd=self.repo)
        (wt / "sub").mkdir()
        for path in (wt, wt / "sub", self.repo, self.repo / "sub"):
            with self.subTest(path=str(path)):
                self.assertEqual(artifacts.base_dir(path), self.repo)

    def test_current_dir(self):
        self.assertIsNone(artifacts.current_dir({}))
        self.assertEqual(artifacts.current_dir({"HERDR_ARTIFACTS_DIR": "/x/y"}), Path("/x/y"))

    def test_is_inside_resolves_symlinks_and_dotdot(self):
        base = self.root / "art"
        (base / "t").mkdir(parents=True)
        self.assertTrue(artifacts.is_inside(base / "t" / "plan.md", base))
        self.assertTrue(artifacts.is_inside(base, base))
        self.assertFalse(artifacts.is_inside(base / ".." / "evil", base))
        self.assertFalse(artifacts.is_inside(self.root / "art2" / "x", base))
        link = base / "t" / "out"
        os.symlink(self.root, link)
        self.assertFalse(artifacts.is_inside(link / "x", base))

    def test_old_session_dirs(self):
        old = artifacts.root_dir(self.repo, "old")
        new = artifacts.root_dir(self.repo, "new")
        for d in (old, new):
            (d / "t").mkdir(parents=True)
            (d / "t" / "f.md").write_text("x", encoding="utf-8")
        past = time.time() - 10 * 3600
        for p in (old / "t" / "f.md", old / "t", old):
            os.utime(p, (past, past))
        self.assertEqual(artifacts.old_session_dirs(self.repo, 3600), [old])
        self.assertEqual(artifacts.old_session_dirs(self.root / "missing", 3600), [])


class FormatTest(unittest.TestCase):
    def test_format_for(self):
        self.assertEqual(artifacts.format_for("planner", "approved"), "plan")
        self.assertEqual(artifacts.format_for("verify", "fixes_needed"), "fix-tasks")
        self.assertEqual(artifacts.format_for("review", "fixes_needed"), "fix-tasks")
        self.assertIsNone(artifacts.format_for("review", "approved"))
        self.assertIsNone(artifacts.format_for("review", "needs_plan"))
        self.assertIsNone(artifacts.format_for("design", "approved"))
        self.assertIsNone(artifacts.format_for("verify", "passed"))

    def test_valid_plan(self):
        self.assertEqual(artifacts.validate_text(VALID_PLAN, "plan"), [])

    def test_valid_fix_tasks(self):
        self.assertEqual(artifacts.validate_text(VALID_FIX, "fix-tasks"), [])

    def test_plan_without_mockups_and_open_questions_is_valid(self):
        text = VALID_PLAN.replace("## Mockups\n- /abs/mockups/a.html\n", "").split("## Open questions")[0]
        self.assertEqual(artifacts.validate_text(text, "plan"), [])

    def test_fix_tasks_need_source_finding(self):
        text = VALID_FIX.replace("- **Source finding:** F1 null deref\n", "")
        self.assertEqual(artifacts.validate_text(text, "fix-tasks"),
                         ["task 'T1' is missing fields: Source finding"])

    def test_fix_tasks_are_not_a_plan(self):
        problems = artifacts.validate_text(VALID_FIX, "plan")
        self.assertIn("missing section '## Decisions'", problems)
        self.assertIn("missing section '## Risks'", problems)

    def test_missing_title_and_sections(self):
        problems = artifacts.validate_text("## Context\nx\n", "plan")
        self.assertIn("missing a '# <title>' heading", problems)
        for s in ("Decisions", "Tasks", "Verification", "Risks"):
            self.assertIn(f"missing section '## {s}'", problems)

    def test_tasks_section_without_tasks(self):
        text = VALID_FIX.split("### T1")[0] + "## Verification\nx\n"
        self.assertEqual(artifacts.validate_text(text, "fix-tasks"), ["section '## Tasks' has no '### T<n>' task"])

    def test_missing_task_fields(self):
        text = VALID_PLAN.replace("- Model/effort: haiku low\n", "").replace("- Acceptance: ok\n", "")
        self.assertEqual(artifacts.validate_text(text, "plan"),
                         ["task 'T2' is missing fields: Model/effort, Acceptance"])

    def test_task_headings_outside_tasks_are_ignored(self):
        text = VALID_FIX + "\n## Notes\n\n### T9\nnothing\n"
        self.assertEqual(artifacts.validate_text(text, "fix-tasks"), [])

    def test_headings_in_code_fences_are_ignored(self):
        text = "```\n# Title\n## Context\n## Tasks\n## Verification\n```\n"
        problems = artifacts.validate_text(text, "fix-tasks")
        self.assertIn("missing a '# <title>' heading", problems)
        self.assertIn("missing section '## Tasks'", problems)

    def test_fenced_field_lines_do_not_count(self):
        text = VALID_FIX.replace("- **Source finding:** F1 null deref\n", "```\nSource finding: x\n```\n")
        self.assertEqual(artifacts.validate_text(text, "fix-tasks"),
                         ["task 'T1' is missing fields: Source finding"])

    def test_section_names_are_case_insensitive(self):
        text = VALID_FIX.replace("## Context", "## context").replace("## Verification", "## VERIFICATION")
        self.assertEqual(artifacts.validate_text(text, "fix-tasks"), [])

    def test_unknown_format(self):
        with self.assertRaises(ValueError):
            artifacts.validate_text("", "nope")

    def test_validate_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "plan.md"
            p.write_text(VALID_PLAN, encoding="utf-8")
            self.assertEqual(artifacts.validate_file(p, "plan"), [])
            problems = artifacts.validate_file(Path(d) / "missing.md", "plan")
            self.assertEqual(len(problems), 1)
            self.assertTrue(problems[0].startswith("cannot read"))

    def test_doc_example_is_valid(self):
        doc = (REPO / "docs" / "TASKS-FORMAT.md").read_text(encoding="utf-8")
        example = doc.split("```markdown\n", 1)[1].split("\n```\n", 1)[0]
        self.assertEqual(artifacts.validate_text(example, "plan"), [])
        self.assertEqual(artifacts.validate_text(example, "fix-tasks"), [])


if __name__ == "__main__":
    unittest.main()
