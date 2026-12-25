import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import REPO, Result  # noqa: E402
from _t1base import T1TestCase  # noqa: E402

REPORT = """# Flow topic

| name | value |
| --- | --- |
| a | 1 |

```ts
const answer: number = 42;
```
"""

EDIT = "flowmarker added after the hook"


def post_write_command(tool):
    config = json.loads((REPO / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    commands = [hook["command"] for entry in config["hooks"]["PostToolUse"] if re.search(entry["matcher"], tool)
                for hook in entry["hooks"]]
    if len(commands) != 1:
        raise AssertionError(f"expected one PostToolUse command for {tool}, got {commands}")
    return commands[0]


class RenderFlowTest(T1TestCase):
    def start(self, **extra):
        aid = self.spawn("research", "--kind", "research")
        env = self.agent_env(aid)
        env.update(extra)
        report = Path(self.meta(aid)["artifacts_dir"]) / "research" / "topic.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(REPORT, encoding="utf-8")
        return aid, env, report

    def run_post_write(self, report, env):
        payload = {"hook_event_name": "PostToolUse", "tool_name": "Write", "cwd": str(self.root),
                   "tool_input": {"file_path": str(report), "content": REPORT},
                   "tool_response": {"filePath": str(report)}}
        env = dict(env, CLAUDE_PLUGIN_ROOT=str(REPO), HERDR_AGENTS_PYTHON=sys.executable)
        return Result(subprocess.run(["/bin/sh", "-c", post_write_command("Write")], env=env,
                                     input=json.dumps(payload), capture_output=True, text=True, timeout=30,
                                     cwd=str(self.root)))

    def finish(self, aid, report, env, henv):
        done = self.done(aid, "done", str(report), env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        waited = self.run_cli("wait", aid, "--close", env=henv)
        self.assertEqual(waited.returncode, 0, waited.stderr)
        return json.loads(waited.stdout)

    def test_hook_creates_page_done_refreshes_it_and_wait_reports_it(self):
        aid, env, report = self.start()
        page = report.with_suffix(".html")

        hook = self.run_post_write(report, env)

        self.assertEqual(hook.returncode, 0, hook.stderr)
        output = hook.json()["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PostToolUse")
        self.assertIn(f": {page} (", output["additionalContext"])
        self.assertTrue(page.is_absolute())
        self.assertTrue(page.is_file())
        html = page.read_text(encoding="utf-8")
        self.assertRegex(html, r"<h1[^>]*>[^<]*Flow topic")
        self.assertIn("<table>", html)
        self.assertIn('<span class="tk-', html)

        report.write_text(f"{REPORT}\n{EDIT}\n", encoding="utf-8")
        notes = report.with_name("notes.md")
        notes.write_text("# Notes\n\nwritten without the hook\n", encoding="utf-8")
        self.assertNotIn(EDIT, page.read_text(encoding="utf-8"))
        self.assertFalse(notes.with_suffix(".html").exists())

        result = self.finish(aid, report, env, self.henv)

        self.assertIn(EDIT, page.read_text(encoding="utf-8"))
        self.assertTrue(notes.with_suffix(".html").is_file())
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["result_file"], str(report))
        self.assertEqual(result.get("html_file"), str(page))

    def test_switch_off_leaves_markdown_only(self):
        aid, env, report = self.start(HERDR_AGENTS_HTML="off")

        hook = self.run_post_write(report, env)

        self.assertEqual((hook.returncode, hook.stdout), (0, ""), hook.stderr)
        self.assertEqual(list(report.parent.glob("*.html")), [])

        result = self.finish(aid, report, env, dict(self.henv, HERDR_AGENTS_HTML="off"))

        self.assertEqual(result["result_file"], str(report))
        self.assertNotIn("html_file", result)
        self.assertEqual(list(report.parent.parent.rglob("*.html")), [])


if __name__ == "__main__":
    unittest.main()
