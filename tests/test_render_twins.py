import hashlib
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import LIB, IsolatedTestCase  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent.render import page, twins  # noqa: E402

FOREIGN = "<!doctype html><title>mine</title>"


class TwinsTestCase(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.session = self.root / "shop" / ".agent-session" / "s1"
        self.slug = self.session / "demo"

    def write(self, path, data="# Report\n\nbody\n"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return path

    def html(self, path):
        return path.with_suffix(".html").read_text(encoding="utf-8")


class IsReportTest(TwinsTestCase):
    def test_reports(self):
        for rel in ("handoff.md", "demo/plan.md", "demo/implementation-1.md", "demo/prompting.md",
                    "demo/research/topic.md", "demo/research/prompt-not-delivered-fix.md",
                    "demo/research/brief.md", "demo/reproduction/bug.md"):
            with self.subTest(rel=rel):
                self.assertTrue(twins.is_report(self.session / rel))
                self.assertTrue(twins.is_report(str(self.session / rel)))

    def test_not_reports(self):
        for rel in ("brief.md", "brief-2.md", "prompt.md", "prompt-1.md", "writer-prompt.md", "prompts/x.md",
                    "prompts/research/x.md", "demo/brief.md", "demo/brief-2.md", "demo/prompt.md",
                    "demo/prompt-a.md", "demo/t1-prompt.md", "demo/prompts/x.md", "demo/mockups/README.md",
                    "demo/baseline/facts.md", "demo/sandbox/a.md", "demo/node_modules/a.md",
                    "demo/research/deep/a.md", ".hidden/plan.md", "demo/.plan.md", "demo/plan.txt", "demo/plan.html",
                    "demo/sandbox/.agent-session/s2/x/plan.md"):
            with self.subTest(rel=rel):
                self.assertFalse(twins.is_report(self.session / rel))
        self.assertFalse(twins.is_report(self.root / "shop" / "src" / "README.md"))
        self.assertFalse(twins.is_report(self.session.parent / "plan.md"))
        self.assertFalse(twins.is_report(self.root / "shop" / "x.agent-session" / "s1" / "demo" / "plan.md"))

    def test_the_real_path_decides(self):
        outside = self.write(self.root / "shop" / "README.md")
        self.slug.mkdir(parents=True)
        (self.slug / "linked.md").symlink_to(outside)
        self.assertFalse(twins.is_report(self.slug / "linked.md"))
        self.write(self.slug / "plan.md")
        (self.root / "short").symlink_to(self.slug)
        self.assertTrue(twins.is_report(self.root / "short" / "plan.md"))


class RenderFileTest(TwinsTestCase):
    def test_page_describes_its_source(self):
        plan = self.write(self.slug / "plan.md")
        self.assertEqual(twins.render_file(plan), self.slug / "plan.html")
        text = self.html(plan)
        self.assertIn(f'content="{hashlib.sha256(plan.read_bytes()).hexdigest()}"', text)
        for value in ("shop", "demo", "plan.md"):
            self.assertIn(f"<dd>{value}</dd>", text)
        self.assertIn(str(plan), text)

    def test_session_level_report_has_no_task(self):
        report = self.write(self.session / "handoff.md")
        twins.render_file(report)
        self.assertIn("<dd>shop</dd>", self.html(report))
        self.assertEqual(self.html(report).count("<dd>"), 3)

    def test_title_and_project(self):
        report = self.write(self.root / "runs" / "result.md")
        twins.render_file(report, title="Retro <r1>", project="my shop")
        self.assertIn("Retro &lt;r1&gt;", self.html(report))
        self.assertIn("<dd>my shop</dd>", self.html(report))

    def test_keeps_the_permissions_of_the_source(self):
        plan = self.write(self.slug / "plan.md")
        plan.chmod(0o600)
        self.assertEqual(twins.render_file(plan).stat().st_mode & 0o777, 0o600)

    def test_invalid_utf8(self):
        plan = self.write(self.slug / "plan.md", b"# A\n\nbad \xff byte\n")
        self.assertIsNotNone(twins.render_file(plan))
        self.assertIn("bad \ufffd byte", self.html(plan))

    def test_size_limit(self):
        plan = self.write(self.slug / "plan.md", b"a\n" * (twins.MAX_BYTES // 2))
        self.assertIsNotNone(twins.render_file(plan))
        big = self.write(self.slug / "big.md", b"a" * (twins.MAX_BYTES + 1))
        self.assertIsNone(twins.render_file(big))
        self.assertFalse(big.with_suffix(".html").exists())

    def test_foreign_page_is_kept(self):
        report = self.write(self.slug / "description.md")
        foreign = self.write(self.slug / "description.html", FOREIGN)
        self.assertIsNone(twins.render_file(report))
        self.assertEqual(foreign.read_text(encoding="utf-8"), FOREIGN)

    def test_own_page_is_replaced(self):
        plan = self.write(self.slug / "plan.md")
        twins.render_file(plan)
        self.write(plan, "# Report\n\nnew text\n")
        self.assertIsNotNone(twins.render_file(plan))
        self.assertIn("new text", self.html(plan))

    def test_page_is_swapped_in_and_not_overwritten_in_place(self):
        plan = self.write(self.slug / "plan.md")
        twins.render_file(plan)
        old = self.html(plan)
        reader = self.root / "reader.html"
        os.link(plan.with_suffix(".html"), reader)
        self.write(plan, "# Report\n\nnew text\n")
        twins.render_file(plan)
        self.assertEqual(reader.read_text(encoding="utf-8"), old)
        self.assertIn("new text", self.html(plan))


class FreshTwinTest(TwinsTestCase):
    def test_follows_content_and_not_time(self):
        plan = self.write(self.slug / "plan.md")
        self.assertIsNone(twins.fresh_twin(plan))
        twins.render_file(plan)
        os.utime(plan, (4_000_000_000, 4_000_000_000))
        self.assertEqual(twins.fresh_twin(plan), self.slug / "plan.html")
        self.write(plan, "# Changed\n")
        os.utime(plan, (1, 1))
        self.assertIsNone(twins.fresh_twin(plan))

    def test_other_template_version_is_outdated(self):
        plan = self.write(self.slug / "plan.md")
        twins.render_file(plan)
        with mock.patch.object(page, "RENDER_VERSION", "next"):
            self.assertIsNone(twins.fresh_twin(plan))

    def test_foreign_page_is_not_fresh(self):
        plan = self.write(self.slug / "plan.md")
        self.write(self.slug / "plan.html", FOREIGN)
        self.assertIsNone(twins.fresh_twin(plan))

    def test_never_raises(self):
        plan = self.write(self.slug / "plan.md")
        twins.render_file(plan)
        plan.unlink()
        for value in (None, "", 5, "a\0b.md", self.slug, plan, self.root / "missing.md"):
            with self.subTest(value=value):
                self.assertIsNone(twins.fresh_twin(value))


class RenderMissingTest(TwinsTestCase):
    def test_only_outdated_reports_in_known_places(self):
        reports = [self.write(self.slug / rel) for rel in
                   ("plan.md", "research/topic.md", "reproduction/bug.md")]
        for rel in ("brief-1.md", "prompts/x.md", "mockups/README.md", "sandbox/a.md"):
            self.write(self.slug / rel)
        self.assertEqual(set(twins.render_missing(self.slug)), {r.with_suffix(".html") for r in reports})
        self.assertEqual(len(list(self.slug.rglob("*.html"))), 3)
        self.assertEqual(twins.render_missing(self.slug), [])
        self.write(reports[1], "# New\n")
        self.assertEqual(twins.render_missing(str(self.slug)), [reports[1].with_suffix(".html")])

    def test_one_bad_file_does_not_stop_the_rest(self):
        self.write(self.slug / "a.md", "# broken\n")
        self.write(self.slug / "b.md", "# good\n")
        real = page.render_page

        def render(text, *args):
            if "broken" in text:
                raise RecursionError("too deep")
            return real(text, *args)

        with mock.patch.object(page, "render_page", render):
            self.assertEqual(twins.render_missing(self.slug), [self.slug / "b.html"])

    def test_no_directory(self):
        self.assertEqual(twins.render_missing(None), [])
        self.assertEqual(twins.render_missing(self.root / "missing"), [])


class RenderCommandTest(TwinsTestCase):
    def test_prints_only_the_absolute_paths(self):
        one = self.write(self.root / "docs" / "one.md")
        brief = self.write(self.slug / "brief.md")
        r = self.run_cli("render", "docs/one.md", str(brief))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, f"{one.with_suffix('.html')}\n{brief.with_suffix('.html')}\n")

    def test_named_file_is_always_rendered_again(self):
        plan = self.write(self.slug / "plan.md")
        for _ in range(2):
            self.assertEqual(self.run_cli("render", str(plan)).stdout, f"{self.slug / 'plan.html'}\n")

    def test_directory(self):
        self.write(self.slug / "plan.md")
        self.write(self.slug / "brief.md")
        r = self.run_cli("render", str(self.slug))
        self.assertEqual((r.returncode, r.stdout), (0, f"{self.slug / 'plan.html'}\n"))
        r = self.run_cli("render", str(self.slug))
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_failures_do_not_stop_the_other_files(self):
        good = self.write(self.slug / "plan.md")
        foreign = self.write(self.slug / "description.md")
        self.write(self.slug / "description.html", FOREIGN)
        big = self.write(self.slug / "big.md", b"a" * (twins.MAX_BYTES + 1))
        for bad in (foreign, big, self.root / "missing.md"):
            with self.subTest(bad=bad.name):
                r = self.run_cli("render", str(bad), str(good))
                self.assertEqual((r.returncode, r.stdout), (1, f"{good.with_suffix('.html')}\n"))
                self.assertIn(bad.name, r.stderr)
        self.assertEqual((self.slug / "description.html").read_text(encoding="utf-8"), FOREIGN)

    def test_a_page_is_never_its_own_source(self):
        page_file = self.write(self.slug / "plan.html", "# not markdown\n")
        r = self.run_cli("render", str(page_file))
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertEqual(page_file.read_text(encoding="utf-8"), "# not markdown\n")

    def test_usage_errors(self):
        plan = self.write(self.slug / "plan.md")
        for args in ((), ("--title", "T", str(plan), str(plan)), ("--title", "T", str(self.slug)),
                     ("--project", "P", str(self.slug)), ("--task", "x", str(plan)), ("--tit", "T", str(plan))):
            with self.subTest(args=args):
                r = self.run_cli("render", *args)
                self.assertEqual((r.returncode, r.stdout), (2, ""))
        self.assertFalse(plan.with_suffix(".html").exists())

    def test_switch_does_not_affect_the_command(self):
        plan = self.write(self.slug / "plan.md")
        r = self.run_cli("render", str(plan), env=self.make_env(HERDR_AGENTS_HTML="off"))
        self.assertEqual(r.stdout, f"{plan.with_suffix('.html')}\n")


if __name__ == "__main__":
    unittest.main()
