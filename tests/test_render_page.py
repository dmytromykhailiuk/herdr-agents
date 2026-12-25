import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import LIB  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent.render.page import GENERATOR, RENDER_VERSION, PageMeta, render_page  # noqa: E402

VOID = {"br", "hr", "img", "input", "link", "meta", "wbr"}
FIRST_BYTES = 4096
SHA = hashlib.sha256(b"source").hexdigest()
HOSTILE = '</title></style></script><script>alert(1)</script>" onx="1'
REPORT = """# Plan: `a.md` & <x>

Intro.

## First

### T1 Parser

### T2 Page

## Second

```python
def run(): return 1
```
"""


class Node:
    def __init__(self, tag, attrs=(), parent=None):
        self.tag = tag
        self.attrs = dict(attrs)
        self.parent = parent
        self.children = []

    @property
    def nodes(self):
        return [child for child in self.children if isinstance(child, Node)]

    @property
    def text(self):
        return "".join(c.text if isinstance(c, Node) else c for c in self.children)

    @property
    def words(self):
        return " ".join(self.text.split())

    def all(self, tag=None, **attrs):
        wanted = {name.rstrip("_"): value for name, value in attrs.items()}
        found = []
        for node in self.nodes:
            if tag in (None, node.tag) and wanted.items() <= node.attrs.items():
                found.append(node)
            found.extend(node.all(tag, **attrs))
        return found

    def one(self, tag=None, **attrs):
        (node,) = self.all(tag, **attrs)
        return node


class Page(HTMLParser):
    def __init__(self, markup):
        super().__init__(convert_charrefs=True)
        self.root = self.node = Node("root")
        self.feed(markup)
        self.close()
        if self.node is not self.root:
            raise AssertionError(f"unclosed <{self.node.tag}>")

    def handle_starttag(self, tag, attrs):
        names = [name for name, _ in attrs]
        if len(names) != len(set(names)):
            raise AssertionError(f"repeated attribute in <{tag}>")
        node = Node(tag, attrs, self.node)
        self.node.children.append(node)
        if tag not in VOID:
            self.node = node

    def handle_startendtag(self, tag, attrs):
        self.node.children.append(Node(tag, attrs, self.node))

    def handle_endtag(self, tag):
        if self.node.tag != tag:
            raise AssertionError(f"</{tag}> closes <{self.node.tag}>")
        self.node = self.node.parent

    def handle_data(self, data):
        self.node.children.append(data)


def meta(**changes):
    values = {
        "file_name": "plan.md",
        "source": "/work/slug/plan.md",
        "sha256": SHA,
        "modified": datetime(2026, 12, 25, 14, 32),
        **changes,
    }
    return PageMeta(**values)


def page(text=REPORT, title=None, **changes):
    return Page(render_page(text, meta(**changes), title)).root


def fields(root):
    return {row.one("dt").words: row.one("dd").words for row in root.one("dl", class_="meta").nodes}


def named_meta(root, name):
    return root.one("meta", name=name).attrs["content"]


class TitleTest(unittest.TestCase):
    def test_h1_becomes_the_page_title_and_is_not_repeated(self):
        root = page()
        heading = root.one("h1")
        self.assertEqual(heading.words, "Plan: a.md & <x>")
        self.assertEqual(heading.one("code").text, "a.md")
        self.assertIn("Plan: a.md & <x>", root.one("title").text)
        self.assertNotIn("Plan:", root.one("article").text)

    def test_file_name_without_h1(self):
        root = page("text")
        self.assertEqual(root.one("h1").words, "plan.md")
        self.assertEqual(root.one("title").text, "plan.md")

    def test_given_title_wins_and_the_h1_of_the_report_is_not_lost(self):
        root = page(title="Retro <1>")
        self.assertEqual(root.one("header", class_="page-head").one("h1").words, "Retro <1>")
        self.assertIn("Retro <1>", root.one("title").text)
        self.assertIn("Plan: a.md & <x>", root.one("article").words)

    def test_given_title_equal_to_the_h1_is_shown_once(self):
        self.assertEqual(len(page("# Same\n\ntext", title="Same").all("h1")), 1)


class MetaTest(unittest.TestCase):
    def test_all_rows(self):
        self.assertEqual(
            fields(page(project="herdr & agents", task="html-reports")),
            {
                "Файл": "plan.md",
                "Проєкт": "herdr & agents",
                "Завдання": "html-reports",
                "Дата": "25 грудня 2026, 14:32",
            },
        )

    def test_rows_without_a_value_are_left_out(self):
        for empty in (None, ""):
            with self.subTest(empty=empty):
                self.assertEqual(list(fields(page(project=empty, task=empty))), ["Файл", "Дата"])
        self.assertEqual(list(fields(page(task="slug"))), ["Файл", "Завдання", "Дата"])

    def test_every_month_in_ukrainian(self):
        names = (
            "січня лютого березня квітня травня червня липня серпня вересня жовтня листопада грудня"
        ).split()
        for number, name in enumerate(names, 1):
            with self.subTest(month=number):
                root = page(modified=datetime(2026, number, 5, 9, 7))
                self.assertEqual(fields(root)["Дата"], f"5 {name} 2026, 09:07")
                self.assertEqual(root.one("time").attrs["datetime"], f"2026-{number:02}-05T09:07")

    @unittest.skipUnless(hasattr(time, "tzset"), "needs tzset")
    def test_aware_date_is_shown_in_local_time(self):
        def restore(value=os.environ.get("TZ")):
            if value is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = value
            time.tzset()

        self.addCleanup(restore)
        os.environ["TZ"] = "XXX-3"
        time.tzset()
        for zone, hour in ((timezone.utc, 22), (timezone(timedelta(hours=-5)), 17)):
            with self.subTest(zone=zone):
                root = page(modified=datetime(2026, 12, 31, hour, 30, tzinfo=zone))
                self.assertEqual(fields(root)["Дата"], "1 січня 2027, 01:30")

    def test_source_is_named(self):
        self.assertIn("/work/slug/plan.md", page().one("footer").text)

    def test_machine_readable_meta_is_at_the_start_of_the_file(self):
        long = "x" * FIRST_BYTES
        markup = render_page(f"# {long}\n", meta(project=long, task=long, source=long))
        head = markup.encode("utf-8")[:FIRST_BYTES].decode("utf-8", "ignore")
        for name, value in (
            ("generator", GENERATOR), ("source-sha256", SHA), ("render-version", RENDER_VERSION),
        ):
            with self.subTest(name=name):
                self.assertIn(f'<meta name="{name}" content="{value}">', head)
                self.assertEqual(named_meta(Page(markup).root, name), value)
        self.assertEqual(GENERATOR, "herdr-agents render")

    def test_language(self):
        for text, lang in (("# Plan\n\n## One\n\n## Two\n", "en"), ("# План\n\n## Один\n\n## Два\n", "uk")):
            with self.subTest(lang=lang):
                root = page(text)
                self.assertEqual(root.one("html").attrs["lang"], "uk")
                for node in (root.one("article"), root.one("h1"), root.one("ul", class_="toc-list")):
                    self.assertEqual(node.attrs["lang"], lang)


class TocTest(unittest.TestCase):
    def outline(self, node):
        return [
            (item.one("a").words if not item.all("ul") else item.nodes[0].words,
             [entry for part in item.nodes if part.tag == "ul" for entry in self.outline(part)])
            for item in node.nodes
        ]

    def test_nested_list(self):
        root = page()
        toc = root.one("ul", class_="toc-list")
        self.assertEqual(
            self.outline(toc),
            [("First", [("T1 Parser", []), ("T2 Page", [])]), ("Second", [])],
        )
        ids = {node.attrs.get("id") for node in root.one("article").all()}
        for link in toc.all("a"):
            self.assertIn(link.attrs["href"].removeprefix("#"), ids)

    def test_h3_before_the_first_h2(self):
        toc = page("### A\n\n### B\n\n## C\n\n### D\n").one("ul", class_="toc-list")
        self.assertEqual(self.outline(toc), [("A", []), ("B", []), ("C", [("D", [])])])

    def test_two_entries_are_enough(self):
        root = page("## A\n\n### B\n")
        self.assertEqual(len(root.all("aside", id="toc")), 1)
        self.assertEqual(root.one("a", class_="toc-open").attrs["href"], "#toc")
        self.assertEqual(len(root.all("div", class_="layout")), 1)

    def test_no_contents_with_fewer_than_two_entries(self):
        for text in ("", "text", "## Only\n", "## Only\n\n#### Deep\n"):
            with self.subTest(text=text):
                root = page(text)
                self.assertEqual(root.all(id="toc"), [])
                self.assertEqual(root.all(class_="toc-open"), [])
                self.assertEqual(root.all("a", href="#toc"), [])
                self.assertEqual(len(root.all("div", class_="layout no-toc")), 1)

    def test_closing_target_does_not_exist(self):
        root = page()
        for class_ in ("toc-close", "toc-scrim"):
            self.assertEqual(root.one("a", class_=class_).attrs["href"], "#-")
        self.assertEqual(root.all(id="-"), [])


class TemplateMarkerTest(unittest.TestCase):
    def test_markers_in_the_report_and_meta_stay_as_written(self):
        source = (LIB / "herdragent/render/assets/report.html").read_text(encoding="utf-8")
        markers = sorted(set(re.findall(r"\{\{[^{}]*\}\}", source)))
        self.assertTrue(markers)
        text = " ".join(markers)
        root = page(
            f"# {text}\n\n## {text}\n\n## B\n\n{text}\n",
            file_name=text, project=text, task=text, source=text,
        )
        self.assertEqual(root.one("h1").words, text)
        self.assertEqual(root.one("article").one("p").words, text)
        self.assertEqual(fields(root)["Файл"], text)
        self.assertEqual(fields(root)["Проєкт"], text)
        self.assertEqual(fields(root)["Завдання"], text)

    def test_no_marker_is_left_in_an_ordinary_page(self):
        self.assertNotIn("{{", render_page(REPORT, meta(project="p", task="t")))

    def test_backslashes_are_kept(self):
        self.assertIn(r"\1 \g<0> C:\new", page(r"`\1 \g<0> C:\new`").one("article").text)


class SafetyTest(unittest.TestCase):
    def shape(self, root):
        return [(node.tag, sorted(node.attrs)) for node in root.all()]

    def test_hostile_meta_does_not_change_the_page(self):
        names = ("file_name", "source", "sha256", "project", "task")
        plain = page(title="t", **dict.fromkeys(names, "x"))
        hostile = page(title=HOSTILE, **dict.fromkeys(names, HOSTILE))
        self.assertEqual(self.shape(hostile), self.shape(plain))
        self.assertIn(HOSTILE, hostile.one("title").text)
        self.assertEqual(hostile.one("header", class_="page-head").one("h1").text, HOSTILE)
        self.assertEqual(fields(hostile)["Проєкт"], HOSTILE)
        self.assertEqual(hostile.one("span", class_="file").attrs["title"], HOSTILE)

    def test_hostile_h1_and_file_name_as_title(self):
        for root in (page(f"# {HOSTILE}\n"), page("text", file_name=HOSTILE)):
            self.assertEqual(root.one("h1").text, HOSTILE)
            self.assertEqual(len(root.all("script")), 1)
            self.assertEqual(len(root.all("style")), 1)

    def test_content_security_policy(self):
        root = page()
        policy = root.one("meta", **{"http-equiv": "Content-Security-Policy"}).attrs["content"]
        script = root.one("script").text
        digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")
        rules = dict(rule.strip().split(" ", 1) for rule in policy.split(";"))
        self.assertEqual(rules, {
            "default-src": "'none'",
            "style-src": "'unsafe-inline'",
            "img-src": "'self' data: file:",
            "script-src": f"'sha256-{digest}'",
            "base-uri": "'none'",
            "form-action": "'none'",
        })
        order = [node.attrs.get("http-equiv", node.tag) for node in root.one("head").nodes]
        self.assertLess(order.index("Content-Security-Policy"), order.index("style"))

    def test_no_external_resources(self):
        text = REPORT + "\n![p](https://x.test/a.png) ![q](//x.test/b.png) [l](https://x.test)\n"
        root = page(text)
        self.assertEqual(root.all("link"), [])
        for node in root.all():
            self.assertNotIn("src", node.attrs, node.tag)
            self.assertFalse([name for name in node.attrs if name.startswith("on")])
        css = root.one("style").text
        self.assertNotIn("@import", css)
        self.assertNotRegex(css, r"url\(\s*[\"']?(https?:|//)")

    def test_ids_are_unique(self):
        text = "\n\n".join(f"## {name}" for name in ("top", "content", "toc", "toc title", "theme", "-", "A", "A"))
        ids = [node.attrs["id"] for node in page(text).all() if "id" in node.attrs]
        self.assertEqual(len(ids), len(set(ids)))


class WithoutScriptTest(unittest.TestCase):
    def test_everything_is_in_the_markup(self):
        root = page()
        self.assertEqual(len(root.all("script")), 1)
        self.assertEqual([n.tag for n in root.all() if "hidden" in n.attrs or "style" in n.attrs], [])
        self.assertTrue(root.one("figure", class_="code").all("span", class_="tk-k"))
        self.assertTrue(root.one("aside", id="toc").all("a"))
        self.assertEqual(root.one("input", id="theme").attrs["type"], "checkbox")

    def test_theme_and_contents_work_from_css(self):
        css = page().one("style").text
        for system, chosen in (("light", "dark"), ("dark", "light")):
            self.assertRegex(
                css,
                rf"@media \(prefers-color-scheme: {system}\) "
                rf"\{{ :root:has\(#theme:checked\) \{{ color-scheme: {chosen}; \}} \}}",
            )
        self.assertIn(".toc:target {", css)

    def test_every_token_class_has_a_colour(self):
        css = page().one("style").text
        for name in "cksnftavidh":
            self.assertRegex(css, rf"\.tk-{name} \{{ color: var\(--tk-")


class StyleCorrectionsTest(unittest.TestCase):
    def test_sticky_header_offset_is_scroll_padding_cancelled_for_header_controls(self):
        css = page().one("style").text
        self.assertIn("--scroll-offset: calc(var(--header) + 24px);", css)
        (selector,) = re.findall(r"([^{}]+)\{[^{}]*scroll-padding-top: var\(--scroll-offset\);[^{}]*\}", css)
        self.assertEqual(selector.strip(), "html")
        self.assertEqual(css.count("scroll-padding"), 1)
        self.assertIn(".site-header :is(a, input) { scroll-margin-top: calc(-1 * var(--scroll-offset)); }", css)
        self.assertEqual(css.count("scroll-margin"), 1)

    def test_code_in_table_cells_is_not_a_chip(self):
        (rule,) = re.findall(r"\.table td code \{([^}]*)\}", page().one("style").text)
        for part in ("padding: 0;", "border: 0;", "background: none;", "overflow-wrap: anywhere;"):
            self.assertIn(part, rule)


HARNESS = """
const run = ({stored, dark, blocked}) => {
  const store = stored ? {"agent-report-theme": stored} : {};
  const box = {checked: false, on: {}, addEventListener(name, call) { this.on[name] = call; }};
  const media = {matches: dark, on: {}, addEventListener(name, call) { this.on[name] = call; }};
  const storage = {getItem: (key) => store[key] ?? null, setItem: (key, value) => { store[key] = value; }};
  const scope = {
    document: {getElementById: (id) => (id === "theme" ? box : null)},
    matchMedia: () => media,
  };
  Object.defineProperty(scope, "localStorage", {
    get() { if (blocked) throw new Error("SecurityError"); return storage; },
  });
  require("vm").runInNewContext(SCRIPT, scope);
  return {
    theme: () => (box.checked !== media.matches ? "dark" : "light"),
    press() { box.checked = !box.checked; box.on.change?.(); },
    system(value) { media.matches = value; media.on.change?.({matches: value}); },
    saved: () => store["agent-report-theme"] ?? null,
  };
};
"""


class ThemeScriptTest(unittest.TestCase):
    def run_js(self, steps):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        code = f"const SCRIPT = {json.dumps(page().one('script').text)};{HARNESS}\n{steps}"
        proc = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_saved_choice_is_applied_on_load(self):
        result = self.run_js("""
        const out = [];
        for (const stored of ["light", "dark"]) for (const dark of [false, true])
          out.push(run({stored, dark}).theme());
        console.log(JSON.stringify(out));
        """)
        self.assertEqual(result, ["light", "light", "dark", "dark"])

    def test_choice_survives_a_system_change(self):
        for blocked in ("false", "true"):
            with self.subTest(blocked=blocked):
                result = self.run_js(f"""
                const page = run({{dark: false, blocked: {blocked}}});
                page.press();
                const out = [page.theme()];
                page.system(true); out.push(page.theme());
                page.system(false); out.push(page.theme());
                page.press(); page.system(true); out.push(page.theme());
                console.log(JSON.stringify([out, page.saved()]));
                """)
                self.assertEqual(result[0], ["dark", "dark", "dark", "light"])
                self.assertEqual(result[1], None if blocked == "true" else "light")

    def test_page_follows_the_system_without_a_choice(self):
        result = self.run_js("""
        const page = run({dark: false});
        const out = [page.theme()];
        page.system(true); out.push(page.theme());
        console.log(JSON.stringify([out, page.saved()]));
        """)
        self.assertEqual(result, [["light", "dark"], None])


if __name__ == "__main__":
    unittest.main()
