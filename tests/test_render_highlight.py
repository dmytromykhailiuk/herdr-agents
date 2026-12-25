import html
import random
import re
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import LIB  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent.render.highlight import highlight, label  # noqa: E402

ALIASES = {
    "js": "js jsx mjs cjs javascript ts tsx typescript",
    "python": "py python",
    "shell": "sh bash zsh shell console",
    "json": "json jsonc",
    "yaml": "yaml yml",
    "html": "html xml svg vue",
    "sql": "sql",
    "diff": "diff patch",
}
LANGS = [alias for names in ALIASES.values() for alias in names.split()]

SAMPLES = {
    "js": """import type { Foo } from "./foo";
// note
export const load = async (id: string, max: number): Promise<Foo> => {
  /* block */
  const url = `${base}/items/${id ? `x-${id}` : "all"}?n=1`;
  return fetchItem<Foo>(url, { retries: 3, pattern: /a[/]b"/gi });
};
const view = <Panel title="Hi" onClick={() => run(1)}>don't <b>stop</b></Panel>;
""",
    "python": """import os
# note
@cached.property
class Reader(Base):
    def read(self, path: Path, *, limit: int = 1_000) -> str:
        \"\"\"Doc "quoted" text.\"\"\"
        return open(path, encoding='utf-8').read(limit) or None
""",
    "shell": """#!/bin/bash
export ROOT="$HOME/work/$(basename "$PWD")"
for id in 41 42; do
  run-it --json 'raw $x' "${id}" | jq -r .mode # tail
done
cat <<'EOF' > out.txt
don't "touch" $this
EOF
echo end
""",
    "json": '{\n  // note\n  "a": "x \\" y",\n  "b": [-1.5e3, true, null]\n}\n',
    "yaml": """# note
name: CI build
on: [push, pull_request]
jobs:
  - run: |
      echo "a: b"

      exit 1
    retries: 3
    enabled: true
    base: &base 'it''s'
    ref: *base
""",
    "html": """<!DOCTYPE html>
<!-- note -->
<a href="x?a=1&amp;b=2" class='y' hidden>T &lt; U</a>
<script>const a = "</b>"; // hi
</script>
<br/>
""",
    "sql": "-- note\nSELECT u.id, COUNT(*) FROM users u WHERE name = 'O''Hara' AND n > 10 AND id = :id;\n",
    "diff": """diff --git a/x b/x
index 111..222 100644
--- a/x
+++ b/x
@@ -1,3 +1,3 @@
 same
-old <a>
+new & "b"
 same
""",
}

EDGE_CASES = [
    "",
    "\n",
    "\r\n",
    " ",
    "<",
    "&",
    "&amp; &lt;b&gt; &#39;",
    "\"'`",
    '<script>alert("x")</script>',
    '"unclosed\nnext line',
    "'unclosed\nnext line",
    '"""unclosed\n"" x',
    "`unclosed ${a + `b ${",
    "/* unclosed\n * x",
    "<!-- unclosed <b>",
    "<a href=\"unclosed>\n",
    "<a <b <",
    "x = /unclosed[/\nnext",
    '"$(echo "${x',
    "cat <<EOF\nno end",
    "key: |\n  text\n\n\n",
    "\\",
    '"\\',
    "a\r\nb: 'c'\r\n+ d\r\n- e\r\n",
    "\u0437\u0432\u0456\u0442 = \"\u0422\u0430\u043a\"  # \u2028 \x0b \x0c \x85 end",
    "}}}))]]",
    "+++\n---\n@@\n",
]

SPAN = re.compile(r'<span class="tk-([a-z])">|</span>')


def text_of(markup):
    return html.unescape(SPAN.sub("", markup))


def tokens(code, lang):
    result = []
    classes = []
    markup = highlight(code, lang)
    pos = 0
    for tag in SPAN.finditer(markup):
        if tag.start() > pos:
            result.append((classes[-1] if classes else "", html.unescape(markup[pos:tag.start()])))
        pos = tag.end()
        if tag.group(1):
            classes.append(tag.group(1))
        else:
            classes.pop()
    result.append(("", html.unescape(markup[pos:])))
    assert not classes
    return result


class HighlightTest(unittest.TestCase):
    maxDiff = None

    def assertTokens(self, code, lang, *expected):
        found = tokens(code, lang)
        for token in expected:
            self.assertIn(token, found, f"{lang}: {code!r}")

    def assertNoClass(self, code, lang, kind):
        self.assertEqual([t for t in tokens(code, lang) if t[0] == kind], [])

    def assertLossless(self, code, lang):
        markup = highlight(code, lang)
        self.assertEqual(text_of(markup), code)
        self.assertNotRegex(SPAN.sub("", markup), r"[<>]")


class InvariantTest(HighlightTest):
    def test_samples_and_edge_cases_keep_their_text_in_every_language(self):
        cases = [*SAMPLES.values(), *EDGE_CASES]
        cases += [case.replace("\n", "\r\n") for case in SAMPLES.values()]
        for lang in [*LANGS, "", "nope"]:
            for code in cases:
                with self.subTest(lang=lang, code=code):
                    self.assertLossless(code, lang)

    def test_every_truncated_sample_keeps_its_text(self):
        for family, sample in SAMPLES.items():
            lang = ALIASES[family].split()[0]
            for end in range(len(sample)):
                with self.subTest(lang=lang, end=end):
                    self.assertLossless(sample[:end], lang)

    def test_random_input_keeps_its_text(self):
        rng = random.Random(7)
        pieces = list("\"'`<>/\\{}()[]$#@:|-+*=&!; \n\t") + [
            "\r\n", "a", "Foo", "1", "${", "$(", "/*", "*/", "<!--", "-->", "<<EOF", "EOF",
            '"""', "script", "<script>", "</", "@@ -1 +1 @@\n", "--- ", "+++ ", "- ", "return ",
        ]
        for _ in range(400):
            code = "".join(rng.choices(pieces, k=rng.randint(1, 40)))
            for names in ALIASES.values():
                lang = names.split()[-1]
                with self.subTest(lang=lang, code=code):
                    self.assertLossless(code, lang)


class LanguageSelectionTest(HighlightTest):
    def test_all_aliases_of_a_language_are_highlighted(self):
        for family, names in ALIASES.items():
            for lang in names.split():
                with self.subTest(lang=lang):
                    self.assertIn('<span class="tk-', highlight(SAMPLES[family], lang))
                    self.assertIn('<span class="tk-', highlight(SAMPLES[family], lang.upper()))

    def test_unknown_language_is_only_escaped(self):
        for lang in ("", "text", "toml", "ini", "css", "scss", "rust"):
            with self.subTest(lang=lang):
                self.assertEqual(highlight("if a < b && c > d", lang), "if a &lt; b &amp;&amp; c &gt; d")

    def test_only_blocks_over_the_limit_lose_highlighting(self):
        line = "return 1\n"
        code = (line * (200_000 // len(line) + 1))[:200_000]
        self.assertIn("<span", highlight(code, "python"))
        self.assertEqual(highlight(code + "<", "python"), code + "&lt;")

    def test_label(self):
        cases = {
            "": "", "   ": "", "text": "", "txt": "", "plain": "", "ts": "ts",
            "ts title=x": "ts", "  python  {1,3}": "python", "toml": "toml", "a<b": "a<b",
        }
        for info, expected in cases.items():
            with self.subTest(info=info):
                self.assertEqual(label(info), expected)


class JavaScriptTest(HighlightTest):
    def test_main_classes(self):
        self.assertTokens(
            SAMPLES["js"], "ts",
            ("k", "import"), ("k", "from"), ("c", "// note"), ("c", "/* block */"), ("k", "const"),
            ("s", '"./foo"'), ("t", "Promise"), ("t", "string"), ("v", "id"), ("n", "3"),
            ("a", "retries"), ("f", "fetchItem"), ("f", "load"), ("k", "return"),
        )

    def test_template_literal_expressions_are_code(self):
        self.assertEqual(
            [t for t in tokens("`a ${f(1)} b ${`c ${2}`} d` + 3", "js") if t[0]],
            [("s", "`a "), ("f", "f"), ("n", "1"), ("s", " b "), ("s", "`c "), ("n", "2"),
             ("s", "`"), ("s", " d`"), ("n", "3")],
        )

    def test_object_in_template_expression_does_not_end_it(self):
        self.assertTokens("`${f({a: 1})} tail`", "js", ("a", "a"), ("n", "1"), ("s", " tail`"))

    def test_regex_only_after_an_unambiguous_token(self):
        for code in ("x = /a[/]'b/g;", "f(/a[/]'b/g)", "return /a[/]'b/g", "() => /a[/]'b/g"):
            with self.subTest(code=code):
                self.assertTokens(code, "js", ("s", "/a[/]'b/g"))
        for code in ("a / b / c", "(a) / b / c", "a[0] / b / c", "4 / 2 / 1", "i++ / b / c"):
            with self.subTest(code=code):
                self.assertNoClass(code, "js", "s")

    def test_jsx(self):
        found = tokens('return <Panel title="Hi" on={run(1)}>don\'t\n<b>x</b></Panel>;', "tsx")
        for kind, text in (("a", "title"), ("s", '"Hi"'), ("a", "on"), ("f", "run"), ("n", "1")):
            self.assertIn((kind, text), found)
        tags = "".join(text for kind, text in found if kind == "t")
        for name in ("<Panel", "<b", "</b", "</Panel"):
            self.assertIn(name, tags)
        self.assertEqual([text for kind, text in found if kind == "s"], ['"Hi"'])

    def test_comparison_and_generics_are_not_jsx(self):
        self.assertNoClass("if (a < b && c > d) {}", "ts", "t")
        self.assertTokens(
            "const m = new Map<string, Foo>(); run(2);", "ts",
            ("t", "Map"), ("t", "string"), ("t", "Foo"), ("f", "run"), ("n", "2"),
        )

    def test_keyword_names_used_as_properties(self):
        self.assertNoClass("item.type; item.default; type = 1", "ts", "k")
        self.assertTokens("({ type: 1 })", "ts", ("a", "type"))


class OtherLanguagesTest(HighlightTest):
    def test_python(self):
        self.assertTokens(
            SAMPLES["python"], "python",
            ("k", "import"), ("c", "# note"), ("t", "Reader"), ("k", "def"), ("f", "read"),
            ("v", "path"), ("t", "Path"), ("n", "1_000"), ("t", "str"), ("f", "open"),
            ("s", '"""Doc "quoted" text."""'), ("a", "encoding"), ("s", "'utf-8'"), ("k", "None"),
        )
        self.assertTokens("x = rf'a' + b\"c\"", "py", ("s", "rf'a'"), ("s", 'b"c"'))

    def test_shell(self):
        self.assertTokens(
            SAMPLES["shell"], "bash",
            ("c", "#!/bin/bash"), ("k", "export"), ("v", "ROOT"), ("v", "$HOME"), ("f", "basename"),
            ("k", "for"), ("v", "id"), ("k", "in"), ("n", "41"), ("k", "do"), ("f", "run-it"),
            ("a", "--json"), ("s", "'raw $x'"), ("v", "${id}"), ("f", "jq"), ("a", "-r"),
            ("c", "# tail"), ("k", "done"), ("s", "don't \"touch\" $this\nEOF"), ("f", "echo"),
        )
        self.assertNoClass("echo a#b", "sh", "c")
        self.assertTokens("x=$((1 << n))\necho hi", "sh", ("f", "echo"))

    def test_console_output_is_plain(self):
        found = tokens("$ git log \\\n  --oneline\nfor example, don't\n$ ls -l\n", "console")
        self.assertIn(("f", "git"), found)
        self.assertIn(("a", "--oneline"), found)
        self.assertIn(("f", "ls"), found)
        self.assertTrue(any(k == "" and "for example, don't\n" in t for k, t in found))

    def test_json(self):
        self.assertTokens(
            SAMPLES["json"], "json",
            ("c", "// note"), ("a", '"a"'), ("s", '"x \\" y"'), ("n", "-1.5e3"),
            ("k", "true"), ("k", "null"),
        )

    def test_yaml(self):
        found = tokens(SAMPLES["yaml"], "yaml")
        for token in (
            ("c", "# note"), ("a", "name"), ("s", "CI build"), ("s", "push"), ("a", "retries"),
            ("n", "3"), ("k", "true"), ("v", "&base"), ("s", "'it''s'"), ("v", "*base"),
        ):
            self.assertIn(token, found)
        block = next(text for kind, text in found if kind == "s" and "exit 1" in text)
        self.assertIn('echo "a: b"', block)
        self.assertNotIn("retries", block)
        self.assertTokens("url: http://x/#a", "yaml", ("s", "http://x/#a"))

    def test_html(self):
        found = tokens(SAMPLES["html"], "html")
        for token in (
            ("c", "<!-- note -->"), ("a", "href"), ("s", '"x?a=1&amp;b=2"'), ("s", "'y'"),
            ("a", "hidden"), ("k", "const"), ("c", "// hi"),
        ):
            self.assertIn(token, found)
        tags = "".join(text for kind, text in found if kind == "t")
        for name in ("<a", "</a", "<script", "</script", "<br"):
            self.assertIn(name, tags)

    def test_sql(self):
        self.assertTokens(
            SAMPLES["sql"], "sql",
            ("c", "-- note"), ("k", "SELECT"), ("f", "COUNT"), ("k", "FROM"),
            ("s", "'O''Hara'"), ("n", "10"), ("v", ":id"),
        )
        self.assertTokens("create table t (id integer)", "sql", ("k", "create"), ("t", "integer"))


class DiffTest(HighlightTest):
    def lines(self, code):
        return [
            (kind, line)
            for kind, text in tokens(code, "diff") if text
            for line in text.splitlines(keepends=True)
        ]

    def test_changed_lines_carry_their_newline_and_headers_are_not_changes(self):
        lines = self.lines(SAMPLES["diff"])
        self.assertEqual(
            [line for line in lines if line[0] in ("i", "d", "h")],
            [("h", "@@ -1,3 +1,3 @@\n"), ("d", "-old <a>\n"), ("i", '+new & "b"\n')],
        )
        self.assertIn(("", " same\n"), lines)

    def test_no_newline_is_left_between_block_spans(self):
        markup = highlight("@@ -1 +1 @@\n-a\n+b\n+c\n", "diff")
        self.assertNotIn("</span>\n", markup)
        self.assertTrue(markup.endswith("\n</span>"))

    def test_crlf_stays_inside_the_block_span(self):
        self.assertIn(("d", "-a\r\n"), self.lines("-a\r\n+b\r\n"))

    def test_changed_lines_that_look_like_a_header(self):
        lines = self.lines("--- a/q.sql\n+++ b/q.sql\n@@ -1,2 +1,2 @@\n--- old\n+++ new\n x\n")
        self.assertIn(("d", "--- old\n"), lines)
        self.assertIn(("i", "+++ new\n"), lines)
        self.assertNotIn(("d", "--- a/q.sql\n"), lines)
        self.assertNotIn(("i", "+++ b/q.sql\n"), lines)

    def test_header_of_a_second_file_without_git_lines(self):
        for counts in ("-1 +1", "-1,9 +1,9"):
            with self.subTest(counts=counts):
                lines = self.lines(
                    f"--- a\n+++ b\n@@ {counts} @@\n-x\n+y\n--- c\n+++ d\n@@ -1 +1 @@\n-z\n+w\n"
                )
                changed = [text for kind, text in lines if kind in ("i", "d")]
                self.assertEqual(changed, ["-x\n", "+y\n", "-z\n", "+w\n"])


class SpeedTest(HighlightTest):
    def check(self, lang):
        units = [
            "a", " ", "\n", '"', "'", "`", '"""', "'''", '\\"', "\\", "/", "/*", "<", "<!--", "(", "{",
            "[", "}", "$", "${", "`${", "$(", '"$(', "=/[", "a/[", "<a ", "<a\n", "<<A\n", "<<A ",
            "<script>", "&", "&a", "#", "@", "@a ", ":", "a:", "a: ", "- ", "- |\n", "a: |\n", "a ", "a#",
            "1", "1e", "1_", "--", "+", "@@", "--- \n", "+++ \n", "const a = (", "a<", "A_", "$ \\\n",
        ]
        prefixes = ["", '"', "'", '"""', "`", "/* ", "<!-- ", "<a b=\"", "x = /", "cat <<E\n", "k: |\n"]
        cases = [(unit * 200_000)[:200_000] for unit in units]
        cases += [(prefix + "a b " * 50_000)[:200_000] for prefix in prefixes]
        for code in cases:
            with self.subTest(code=code[:12]):
                started = time.process_time()
                markup = highlight(code, lang)
                elapsed = time.process_time() - started
                self.assertLess(elapsed, 2)
                self.assertEqual(text_of(markup), code)

    def test_hostile_ts(self):
        self.check("ts")

    def test_hostile_python(self):
        self.check("python")

    def test_hostile_bash(self):
        self.check("bash")

    def test_hostile_console(self):
        self.check("console")

    def test_hostile_json(self):
        self.check("json")

    def test_hostile_yaml(self):
        self.check("yaml")

    def test_hostile_html(self):
        self.check("html")

    def test_hostile_sql(self):
        self.check("sql")

    def test_hostile_diff(self):
        self.check("diff")


if __name__ == "__main__":
    unittest.main()
