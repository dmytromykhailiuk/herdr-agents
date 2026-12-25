import unittest

from _base import IsolatedTestCase

TITLE = "Retro r1"
PROJECT = "my \u043f\u0440\u043e\u0454\u043a\u0442"


def consumer_argv(path, title, project):
    """argv agent-verify-loop passes to herdr-agent: `render_report` in transports/herdr.py."""
    return ["render", "--title", title, "--project", project, path]


class RenderCliContractTest(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.report = self.root / "runs" / "r1" / "retro" / "result.md"
        self.report.parent.mkdir(parents=True)
        self.report.write_text("retro: keep\n\n## Findings\n\n- first\n", encoding="utf-8")
        self.page = self.report.with_suffix(".html")

    def render(self):
        source = self.report.read_bytes() if self.report.exists() else None
        result = self.run_cli(*consumer_argv(str(self.report), TITLE, PROJECT))
        self.assertEqual(self.report.read_bytes() if self.report.exists() else None, source)
        return result

    def assert_page_printed(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"{self.page}\n")
        self.assertTrue(self.page.is_absolute())
        self.assertTrue(self.page.is_file())
        return self.page.read_text(encoding="utf-8")

    def assert_refused(self, result):
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_page_path_is_printed_and_page_carries_title_and_project(self):
        text = self.assert_page_printed(self.render())
        self.assertRegex(text, f"<title>{TITLE}[^<]*</title>")
        self.assertRegex(text, f"<h1[^>]*>{TITLE}</h1>")
        self.assertIn(f"<dd>{PROJECT}</dd>", text)

    def test_second_call_updates_the_same_page(self):
        self.assert_page_printed(self.render())
        self.report.write_text("retro: changed\n\n- second finding\n", encoding="utf-8")
        text = self.assert_page_printed(self.render())
        self.assertIn("second finding", text)
        self.assertEqual(list(self.report.parent.glob("*.html")), [self.page])

    def test_missing_report_prints_no_path(self):
        self.report.unlink()
        self.assert_refused(self.render())
        self.assertFalse(self.page.exists())

    def test_foreign_page_is_left_untouched(self):
        foreign = b"<!doctype html><title>mine</title>"
        self.page.write_bytes(foreign)
        self.assert_refused(self.render())
        self.assertEqual(self.page.read_bytes(), foreign)


if __name__ == "__main__":
    unittest.main()
