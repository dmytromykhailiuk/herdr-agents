import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import IsolatedTestCase  # noqa: E402

FOREIGN = "<!doctype html><title>mine</title>"
SHOW = ("HTML version of this report for the user: {page} (updated on every edit). Whenever you show the user where "
        "this report is, print this path on its own line instead of the .md path.")
KEEP = " Keep passing the .md path to `done` and to other agents."


class PostWriteTest(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.session = self.root / "repo" / ".agent-session" / "s1"
        self.slug = self.session / "demo"

    def write(self, path, text="# Report\n\nbody\n"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def hook(self, path, tool="Write", env=None, **payload):
        data = {"hook_event_name": "PostToolUse", "tool_name": tool, "cwd": str(self.root),
                "tool_input": {"file_path": str(path)}, "tool_response": {"filePath": str(path)}, **payload}
        r = self.run_hook("post-write", data, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def context(self, result):
        output = result.json()["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PostToolUse")
        return output["additionalContext"]

    def test_write_creates_page_and_names_it_once(self):
        plan = self.write(self.slug / "plan.md")
        page = plan.with_suffix(".html")
        text = self.context(self.hook(plan))
        self.assertEqual(text, SHOW.format(page=page))
        self.assertIn("body", page.read_text(encoding="utf-8"))
        self.write(plan, "# Report\n\nedited\n")
        self.assertEqual(self.hook(plan, tool="Edit").stdout, "")
        self.assertIn("edited", page.read_text(encoding="utf-8"))

    def test_interactive_agent_is_also_told_to_keep_passing_the_markdown_path(self):
        plan = self.write(self.slug / "plan.md")
        text = self.context(self.hook(plan, env=self.make_env(HERDR_AGENT_INTERACTIVE="1")))
        self.assertEqual(text, SHOW.format(page=self.slug / "plan.html") + KEEP)

    def test_any_name_in_research(self):
        report = self.write(self.slug / "research" / "prompt-not-delivered-fix.md")
        self.assertIn(str(report.with_suffix(".html")), self.context(self.hook(report)))

    def test_response_path_wins_and_input_path_is_the_fallback(self):
        actual = self.write(self.slug / "plan.md")
        r = self.hook(self.slug / "other.md", tool_response={"filePath": str(actual)})
        self.assertIn(str(actual.with_suffix(".html")), self.context(r))
        for n, response in enumerate((None, "ok", {}, {"filePath": None})):
            with self.subTest(response=response):
                report = self.write(self.slug / f"report-{n}.md")
                self.assertIn(str(report.with_suffix(".html")), self.context(self.hook(report, tool_response=response)))

    def test_other_files_are_left_alone(self):
        for path in (self.slug / "prompts/x.md", self.slug / "brief-2.md", self.slug / "mockups/README.md",
                     self.slug / "baseline/facts.md", self.root / "repo/src/README.md", self.slug / "notes.txt"):
            with self.subTest(path=path):
                self.write(path, "# About .agent-session\n")
                self.assertEqual(self.hook(path).stdout, "")
                self.assertEqual(list(path.parent.glob("*.html")), [])

    def test_foreign_page_is_kept(self):
        report = self.write(self.slug / "description.md")
        page = self.write(self.slug / "description.html", FOREIGN)
        self.assertEqual(self.hook(report).stdout, "")
        self.assertEqual(page.read_text(encoding="utf-8"), FOREIGN)

    def test_switches(self):
        plan = self.write(self.slug / "plan.md")
        for name in ("HERDR_AGENTS", "HERDR_AGENTS_HTML"):
            with self.subTest(name=name):
                self.assertEqual(self.hook(plan, env=self.make_env(**{name: "off"})).stdout, "")
                self.assertFalse(plan.with_suffix(".html").exists())

    def test_errors_never_block_the_agent(self):
        missing = self.slug / "missing.md"
        self.assertEqual(self.hook(missing).stdout, "")
        for raw in ("", "{.agent-session", '[".agent-session"]', '{"tool_input": ".agent-session"}',
                    json.dumps({"tool_input": {"file_path": 5}, "x": ".agent-session"})):
            with self.subTest(raw=raw):
                r = self.run_hook("post-write", raw)
                self.assertEqual((r.returncode, r.stdout), (0, ""))

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_unwritable_directory_is_logged(self):
        plan = self.write(self.slug / "plan.md")
        self.slug.chmod(0o555)
        self.addCleanup(self.slug.chmod, 0o755)
        r = self.hook(plan)
        self.assertEqual(r.stdout, "")
        self.assertIn("post-write", r.stderr)


if __name__ == "__main__":
    unittest.main()
