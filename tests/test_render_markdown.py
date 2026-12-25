import re
import subprocess
import sys
import time
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import LIB  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent.render.markdown import convert  # noqa: E402

VOID = {"br", "hr", "img", "input", "wbr"}
RESERVED = ("top", "content", "toc", "toc-title", "theme", "-")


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
        found = []
        for node in self.nodes:
            wanted = {name.rstrip("_"): value for name, value in attrs.items()}
            if tag in (None, node.tag) and wanted.items() <= node.attrs.items():
                found.append(node)
            found.extend(node.all(tag, **attrs))
        return found


class Tree(HTMLParser):
    def __init__(self, markup):
        super().__init__(convert_charrefs=True)
        self.root = self.node = Node("root")
        self.feed(markup)
        self.close()
        if self.node is not self.root:
            raise AssertionError(f"unclosed <{self.node.tag}> in {markup}")

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.node)
        self.node.children.append(node)
        if tag not in VOID:
            self.node = node

    def handle_endtag(self, tag):
        if self.node.tag != tag:
            raise AssertionError(f"</{tag}> closes <{self.node.tag}>")
        self.node = self.node.parent

    def handle_data(self, data):
        self.node.children.append(data)


def tree(text):
    return Tree(convert(text).body).root


def lines(node):
    parts = [[]]
    for child in node.children:
        if isinstance(child, Node) and child.tag == "br":
            parts.append([])
        else:
            parts[-1].append(child.text if isinstance(child, Node) else child)
    return [" ".join("".join(part).split()) for part in parts]


def rows(text):
    return [[cell.words for cell in row.nodes] for row in tree(text).all("tr")]


class ImportTest(unittest.TestCase):
    def test_needs_no_installed_package_and_adds_no_top_level_mistune(self):
        code = (
            "import sys\n"
            "sys.modules['typing_extensions'] = None\n"
            f"sys.path.insert(0, {str(LIB)!r})\n"
            "import herdragent.render.markdown as m\n"
            "assert 'mistune' not in sys.modules\n"
            "assert 'a</p>' in m.convert('a').body\n"
        )
        run = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)


class TitleTest(unittest.TestCase):
    def test_first_h1_is_the_title_and_leaves_the_body(self):
        doc = convert("intro\n\n# Plan: `a.md` & <x>\n\ntext\n")
        self.assertEqual(doc.title, "Plan: a.md & <x>")
        self.assertEqual(doc.title_html, "Plan: <code>a.md</code> &amp; &lt;x&gt;")
        self.assertNotIn("Plan", doc.body)
        self.assertEqual(Tree(doc.body).root.all("h1"), [])

    def test_document_without_h1(self):
        doc = convert("## Part\n\ntext\n")
        self.assertIsNone(doc.title)
        self.assertIsNone(doc.title_html)
        self.assertIn("text", doc.body)

    def test_later_h1_stays_in_the_body(self):
        doc = convert("# One\n\n# Two\n")
        self.assertEqual(doc.title, "One")
        self.assertEqual([h.words for h in Tree(doc.body).root.all("h1")], ["Two"])

    def test_quoted_h1_is_not_the_title(self):
        self.assertEqual(convert("> # Quote\n\n# Real\n").title, "Real")

    def test_empty_document(self):
        doc = convert("")
        self.assertEqual((doc.title, doc.body, doc.toc, doc.lang), (None, "", (), "en"))


class HeadingTest(unittest.TestCase):
    def ids(self, text):
        return [node.attrs["id"] for node in tree(text).all() if re.fullmatch("h[1-6]", node.tag)]

    def test_heading_has_id_and_anchor(self):
        for level in range(2, 7):
            with self.subTest(level=level):
                (heading,) = tree("#" * level + " Open questions").all(f"h{level}")
                self.assertEqual(heading.attrs["id"], "open-questions")
                self.assertEqual(
                    heading.nodes[0].attrs,
                    {"class": "anchor", "href": "#open-questions", "aria-hidden": "true", "tabindex": "-1"},
                )
                self.assertEqual(heading.text, "#Open questions")

    def test_task_heading(self):
        doc = convert("### T1 Build `x`\n\n### T12\n\n### T1 Again\n")
        headings = Tree(doc.body).root.all("h3")
        self.assertEqual([h.attrs["id"] for h in headings], ["t1", "t12", "t1-2"])
        self.assertEqual(headings[0].all("span", class_="task-id")[0].text, "T1")
        self.assertEqual(headings[0].text, "#T1 Build x")
        self.assertEqual(doc.toc[0].html, "T1 Build <code>x</code>")

    def test_only_a_task_number_makes_a_task_heading(self):
        for text in ("### T1x Name", "### Task", "## T1 Name", "### See T1"):
            with self.subTest(text=text):
                self.assertEqual(tree(text).all("span", class_="task-id"), [])

    def test_repeated_headings(self):
        self.assertEqual(self.ids("## Same\n## Same\n## Same\n"), ["same", "same-2", "same-3"])

    def test_generated_id_never_collides_with_a_real_heading(self):
        ids = self.ids("## Same\n## Same-2\n## Same\n## Same\n")
        self.assertEqual(len(set(ids)), 4)

    def test_reserved_ids_are_not_used(self):
        ids = self.ids("".join(f"## {name}\n" for name in ("Top", "Content", "Toc", "Toc-title", "Theme", "-", "!")))
        self.assertEqual(len(set(ids)), 7)
        self.assertFalse(set(ids) & set(RESERVED))
        self.assertNotIn("", ids)

    def test_id_alphabet(self):
        (name,) = self.ids('## \u041f\u043b\u0430\u043d "x" <b> a_b & 100% (\u0439)\n')
        self.assertRegex(name, r"^[\w-]+$")
        self.assertTrue(name.startswith("\u043f\u043b\u0430\u043d"))

    def test_toc_has_h2_and_h3_without_links(self):
        doc = convert("# A\n## B [link](http://x) `c`\n### D https://e.com\n#### E\n")
        self.assertEqual([(item.level, item.id) for item in doc.toc],
                         [(int(h.tag[1]), h.attrs["id"]) for h in Tree(doc.body).root.all() if h.tag in ("h2", "h3")])
        self.assertEqual([item.html for item in doc.toc], ["B link <code>c</code>", "D https://e.com"])


class LangTest(unittest.TestCase):
    CYRILLIC = "\u0437\u0432\u0456\u0442 "

    def test_language_by_share_of_cyrillic_letters(self):
        self.assertEqual(convert(self.CYRILLIC * 4 + "word " * 6).lang, "uk")
        self.assertEqual(convert(self.CYRILLIC * 3 + "word " * 7).lang, "en")

    def test_code_is_not_counted(self):
        code = "`" + "code " * 50 + "`\n\n```\n" + "code " * 50 + "\n```\n"
        self.assertEqual(convert(self.CYRILLIC + code).lang, "uk")


class TableTest(unittest.TestCase):
    def test_wrapper(self):
        (box,) = tree("|a|b|\n|-|-|\n|1|2|\n").all("div", class_="table")
        self.assertEqual(
            box.attrs,
            {"class": "table", "role": "region", "aria-label": "Таблиця", "tabindex": "0"},
        )
        self.assertEqual([node.tag for node in box.nodes], ["table"])
        self.assertEqual([node.tag for node in box.nodes[0].nodes], ["thead", "tbody"])

    def test_short_row_is_padded(self):
        self.assertEqual(rows("|a|b|c|\n|-|-|-|\n|1|\n|1|2|3|\n"),
                         [["a", "b", "c"], ["1", "", ""], ["1", "2", "3"]])
        self.assertEqual(rows("a|b|c\n-|-|-\n1|2\n"), [["a", "b", "c"], ["1", "2", ""]])

    def test_extra_cells_stay_in_the_last_cell(self):
        self.assertEqual(rows("|a|b|\n|-|-|\n|1|2|3|4|\n"), [["a", "b"], ["1", "2|3|4"]])
        self.assertEqual(rows("a|b\n-|-\n1|2|3\n"), [["a", "b"], ["1", "2|3"]])

    def test_unescaped_pipe_in_the_last_code_cell_keeps_the_code(self):
        (code,) = tree("|a|b|\n|-|-|\n|1|`x | y`|\n").all("code")
        self.assertEqual(code.text, "x | y")

    def test_escaped_pipe_in_row_header_and_code(self):
        text = "| a \\| b | `c \\| d` |\n|---|---|\n| 1 \\| 2 | `3 \\| 4` |\n"
        self.assertEqual(rows(text), [["a | b", "c | d"], ["1 | 2", "3 | 4"]])
        self.assertEqual([code.text for code in tree(text).all("code")], ["c | d", "3 | 4"])

    def test_table_in_list_item_and_quote(self):
        (item,) = tree("1. files:\n   | a | b |\n   |---|---|\n   | 1 | 2 |\n").all("li")
        self.assertEqual(len(item.all("td")), 2)
        (quote,) = tree("> | a | b |\n> |---|---|\n> | 1 | 2 |\n").all("blockquote")
        self.assertEqual(len(quote.all("td")), 2)

    def test_many_rows_are_fast(self):
        unit = "a|b\n-|-\n"
        text = unit * (20_000 // len(unit)) + "1|2|3\n"
        started = time.perf_counter()
        body = convert(text).body
        self.assertLess(time.perf_counter() - started, 1)
        self.assertIn("2|3", body)


class ListTest(unittest.TestCase):
    def test_nested_lists(self):
        for text in ("- a\n  - b\n    - c\n", "1. a\n   1. b\n      1. c\n", "1. a\n   - b\n     - c\n"):
            with self.subTest(text=text):
                items = tree(text).all("li")
                self.assertEqual(len(items), 3)
                self.assertEqual([len(item.all("li")) for item in items], [2, 1, 0])

    def test_list_right_after_a_paragraph(self):
        for text, tag in (("para\n- a\n- b\n", "ul"), ("para\n1. a\n2. b\n", "ol")):
            with self.subTest(tag=tag):
                nodes = tree(text).nodes
                self.assertEqual([node.tag for node in nodes], ["p", tag])
                self.assertEqual([item.words for item in nodes[1].nodes], ["a", "b"])

    def test_code_in_list_item(self):
        items = tree("1. run:\n   ```sh\n   a\n     b\n   ```\n2. next\n").all("li")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].all("code")[0].text, "a\n  b")

    def test_fields(self):
        text = (
            "- **Repo:** /a/b\n"
            "- **Steps:**\n"
            "  1. one\n"
            "     ```sh\n     ls\n     ```\n"
            "  2. two\n"
        )
        (fields,) = tree(text).all("ul", class_="fields")
        self.assertEqual([item.tag for item in fields.nodes], ["li", "li"])
        for item in fields.nodes:
            self.assertEqual([node.tag for node in item.nodes], ["strong", "div"])
        repo, steps = fields.nodes
        self.assertEqual((repo.nodes[0].text, repo.nodes[1].text), ("Repo:", "/a/b"))
        self.assertEqual(steps.nodes[0].text, "Steps:")
        self.assertEqual(len(steps.nodes[1].all("li")), 2)
        self.assertEqual(len(steps.nodes[1].all("figure")), 1)

    def test_loose_fields(self):
        (fields,) = tree("- **A:** x\n\n- **B:** y\n\n  z\n").all("ul", class_="fields")
        self.assertEqual([[n.tag for n in item.nodes] for item in fields.nodes], [["strong", "div"]] * 2)
        self.assertEqual(fields.nodes[1].nodes[1].words, "y z")

    def test_not_fields(self):
        for text in ("- **A:** x\n- y\n", "- **A** x\n", "- see **A:** x\n", "1. **A:** x\n", "- [ ] **A:** x\n"):
            with self.subTest(text=text):
                self.assertEqual(tree(text).all("ul", class_="fields"), [])

    def test_checkboxes_in_tight_and_loose_lists(self):
        for gap in ("\n", "\n\n"):
            with self.subTest(gap=gap):
                items = tree(f"- [x] done{gap}- [ ] open{gap}- plain\n").all("li")
                boxes = [item.nodes[0] for item in items[:2]]
                self.assertEqual([box.tag for box in boxes], ["input", "input"])
                for box, label, checked in zip(boxes, ("Виконано", "Не виконано"), (True, False)):
                    self.assertEqual(box.attrs["type"], "checkbox")
                    self.assertIn("disabled", box.attrs)
                    self.assertEqual("checked" in box.attrs, checked)
                    self.assertEqual(box.attrs["aria-label"], label)
                self.assertEqual([item.words for item in items], ["done", "open", "plain"])
                self.assertEqual(items[2].all("input"), [])


class CodeTest(unittest.TestCase):
    def test_block_with_language(self):
        (figure,) = tree("```python title=x\ndef f(): pass\n```\n").all("figure", class_="code")
        self.assertEqual([node.tag for node in figure.nodes], ["figcaption", "pre"])
        self.assertEqual(figure.nodes[0].text, "python")
        self.assertEqual(figure.nodes[1].attrs, {"tabindex": "0"})
        (code,) = figure.nodes[1].nodes
        self.assertEqual((code.tag, code.text), ("code", "def f(): pass"))
        self.assertTrue(code.all("span", class_="tk-k"))

    def test_block_without_language(self):
        for text in ("```\na <b>\n```\n", "```text\na <b>\n```\n", "    a <b>\n"):
            with self.subTest(text=text):
                (figure,) = tree(text).all("figure", class_="code")
                self.assertEqual([node.tag for node in figure.nodes], ["pre"])
                self.assertEqual(figure.text, "a <b>")

    def test_markdown_in_code_is_untouched(self):
        source = "# x\n\n- [ ] **a** <br> \\| &lt;\n"
        self.assertEqual(tree(f"```md\n{source}```\n").all("code")[0].text, source[:-1])

    def test_long_path_breaks_after_each_folder(self):
        body = convert("`/Users/me/a.md` `dir/` `a / b` `</p>`").body
        self.assertIn("<code>/Users/<wbr>me/<wbr>a.md</code>", body)
        self.assertIn("<code>dir/</code>", body)
        self.assertIn("<code>a / b</code>", body)
        self.assertEqual([c.text for c in Tree(body).root.all("code")], ["/Users/me/a.md", "dir/", "a / b", "</p>"])


class RawHtmlTest(unittest.TestCase):
    def test_html_is_shown_as_text(self):
        for text in (
            "<script>alert(1)</script>",
            "see <placeholder> and <script>alert(1)</script>",
            "<placeholder>",
            '<div onclick="x">\ntext\n</div>',
            "<!-- note -->",
            "- <img src=x onerror=y>",
            "<path:line>",
        ):
            with self.subTest(text=text):
                root = tree(text)
                self.assertEqual(root.words, " ".join(text.removeprefix("- ").split()))
                self.assertLessEqual({node.tag for node in root.all()}, {"p", "ul", "li"})

    def test_html_in_headings_and_cells(self):
        doc = convert("# <script>\n## <b>x</b>\n\n|<i>|b|\n|-|-|\n|<u>|2|\n")
        self.assertEqual((doc.title, doc.title_html), ("<script>", "&lt;script&gt;"))
        self.assertEqual(doc.toc[0].html, "&lt;b&gt;x&lt;/b&gt;")
        self.assertFalse({"script", "b", "i", "u"} & {node.tag for node in Tree(doc.body).root.all()})

    def test_br_is_a_line_break(self):
        for tag in ("<br>", "<br/>", "<br />"):
            for text in (f"a{tag}b **c**", f"a\n{tag}\nb **c**", f"{tag}\nb **c**", f"{tag}b **c**",
                         f"- a\n  {tag}\n  b **c**", f"> {tag}\n> b **c**", f"|x|y|\n|-|-|\n|a{tag}b|**c**|"):
                with self.subTest(text=text):
                    root = tree(text)
                    self.assertEqual(len(root.all("br")), 1)
                    self.assertEqual(root.all("strong")[0].text, "c")
                    self.assertNotIn("<", root.text)

    def test_character_references_become_escaped_characters(self):
        self.assertIn("&lt;b&gt;", convert("&lt;b&gt;").body)
        self.assertEqual(tree("&lt;b&gt; &amp;lt; \\&lt;").words, "<b> &lt; &lt;")


class CharacterReferenceTest(unittest.TestCase):
    def test_ampersands_in_prose_and_urls_stay(self):
        for text in (
            "a&section=2", "&timestamp", "&region", "&copy=1", "&timestamp=5;", "&region;",
            "https://api.example.com/items?user=1&timestamp=5&region=eu",
        ):
            with self.subTest(text=text):
                root = tree(text)
                self.assertEqual(root.words, text)
                self.assertEqual([a.attrs["href"] for a in root.all("a")], [text] if "://" in text else [])

    def test_complete_references_are_decoded(self):
        self.assertEqual(tree("&amp; &copy; &#169; &#xA9;").words, "& \u00a9 \u00a9 \u00a9")


class DefinitionTest(unittest.TestCase):
    def test_unused_definition_is_text_at_its_place(self):
        for text, tags, shown in (
            ("[R1]: fixed", ["p"], "[R1]: fixed"),
            ('a\n\n[R1]: fixed "in <v2>"\n\nb', ["p"] * 3, 'a [R1]: fixed "in <v2>" b'),
            ("[R1]: fixed\n'two\nlines'\n", ["p"], "[R1]: fixed 'two lines'"),
            ("- [R1]: fixed\n- [R2]: open\n", ["ul", "li", "li"], "[R1]: fixed [R2]: open"),
            ("- a\n\n  [R1]: fixed\n", ["ul", "li", "p", "p"], "a [R1]: fixed"),
            ("> [R1]: fixed\n", ["blockquote", "p"], "[R1]: fixed"),
            ("> - [R1]: fixed\n", ["blockquote", "ul", "li"], "[R1]: fixed"),
            ("[R1]: javascript:alert(1)", ["p"], "[R1]: javascript:alert(1)"),
        ):
            with self.subTest(text=text):
                root = tree(text)
                self.assertEqual([node.tag for node in root.all()], tags)
                self.assertEqual(root.words, shown)

    def test_neighbours_are_separate_lines(self):
        for text in ("[R1]: fixed\n[R2]: open\nnext\n", "- [R1]: fixed\n  [R2]: open\n  next\n"):
            with self.subTest(text=text):
                root = tree(text)
                (block,) = root.all("li") or root.all("p")
                self.assertEqual(lines(block), ["[R1]: fixed", "[R2]: open", "next"])

    def test_used_definition_is_hidden(self):
        for text in (
            "[name][r]\n\n[r]: https://a.b 'tip'\n",
            "[r]: https://a.b 'tip'\n\n[name][R]\n",
            "[name][r]\n\n> [r]: https://a.b 'tip'\n",
            "[name][r]\n\n- [r]: https://a.b 'tip'\n",
            "- **[name][r]**\n\n[r]: https://a.b 'tip'\n",
        ):
            with self.subTest(text=text):
                root = tree(text)
                (link,) = root.all("a")
                self.assertEqual((link.attrs, link.text), ({"href": "https://a.b", "title": "tip"}, "name"))
                self.assertEqual(root.words, "name")

    def test_definition_used_only_in_the_title_is_hidden(self):
        doc = convert("# [name][r]\n\n[r]: https://a.b\n")
        self.assertEqual((doc.title, doc.body), ("name", ""))

    def test_repeated_definition_that_is_not_used_is_text(self):
        root = tree("[name][r]\n\n[r]: https://a.b\n[r]: other 'title'\n\n> [R]: third\n")
        self.assertEqual([a.attrs["href"] for a in root.all("a")], ["https://a.b"])
        self.assertEqual([p.words for p in root.all("p")], ["name", "[r]: other 'title'", "[R]: third"])


class LineLabelTest(unittest.TestCase):
    def test_each_label_starts_a_line(self):
        for text in (
            "Retro: a\nWent well: b\nWent badly: c\nLessons: d",
            "Ретро: a\nЩо добре: b\nЇжа й інше: c\nУроки: d",
            "**Retro:** a\n**Went well**: b\n__Уроки:__ c\n**Їжа**: d",
        ):
            for prefix in ("", "1. ", "> "):
                with self.subTest(text=text, prefix=prefix):
                    root = tree(prefix + text)
                    (block,) = root.all("li") or root.all("p")
                    self.assertEqual(lines(block), re.sub(r"\*\*|__", "", text).split("\n"))

    def test_other_wrapped_lines_stay_joined(self):
        for line in (
            "and more words", "New sentence here", "lower: x", "https://a.b/c: x", "Https://a.b/c", "C:/dir/a b",
            "Makefile:12 fails", "Src/a.py: x", "See v1.2: x", "A" + "b" * 60 + ": x", "`Code: x`", "**Bold** x: y",
            "що далі: x", "Нове речення тут",
        ):
            with self.subTest(line=line):
                root = tree(f"first line\n{line}\nlast line")
                self.assertEqual(root.all("br"), [])
                self.assertEqual(root.words, f"first line {re.sub('[*`]', '', line)} last line")

    def test_wrapped_label_line_stays_joined_before_the_next_label(self):
        (block,) = tree("Retro: a\nmore words\nLessons: b").all("p")
        self.assertEqual(lines(block), ["Retro: a more words", "Lessons: b"])

    def test_label_after_a_break_adds_no_empty_line(self):
        for text in ("a<br>\nLabel: b", "a  \nLabel: b", "a\n<br>\nLabel: b"):
            with self.subTest(text=text):
                self.assertEqual(lines(tree(text).all("p")[0]), ["a", "Label: b"])

    def test_heading_stays_one_line(self):
        self.assertEqual(tree("a\n\nFoo\nBar: b\n---\n").all("br"), [])


class SpeedTest(unittest.TestCase):
    def test_large_documents_are_fast(self):
        shapes = {
            "unused definitions": lambda i: f"[R{i}]: x{i}\n",
            "used definitions": lambda i: f"[a{i}]\n\n[a{i}]: x\n\n",
            "repeated definitions": lambda i: "[a]: b\n",
            "definitions and lists": lambda i: "[a]: b\n\n- [c]: d\n\n",
            "definitions and quotes": lambda i: "> [a]: b\n\n[c]: d\n\n",
            "unclosed titles": lambda i: '[a]: b "\n',
            "labels": lambda i: "A: b\n",
            "bold labels": lambda i: "**A:** b\n",
            "wrapped lines": lambda i: "A\n",
            "refused links": lambda i: "[a](x:y)\n",
        }
        for name, unit in shapes.items():
            with self.subTest(shape=name):
                text = "".join(unit(i) for i in range(20_000 // len(unit(0)) + 1))
                started = time.perf_counter()
                convert(text)
                self.assertLess(time.perf_counter() - started, 1)


class LinkTest(unittest.TestCase):
    def test_allowed_links(self):
        for address in ("http://a.b/c", "https://a.b/?x=1&y=2", "mailto:a@b.c", "../a/b.md", "/a", "#t1", "a/b.py:12"):
            with self.subTest(address=address):
                (link,) = tree(f"[name]({address})").all("a")
                self.assertEqual((link.attrs, link.text), ({"href": address}, "name"))

    def test_bare_and_angle_links(self):
        for text in ("https://a.b/c.", "<https://a.b/c>", "**https://a.b/c**"):
            with self.subTest(text=text):
                self.assertEqual([a.attrs["href"] for a in tree(text).all("a")], ["https://a.b/c"])

    REFUSED = {
        "javascript:alert(1)": "javascript:alert(1)",
        "JavaScript:alert(1)": "JavaScript:alert(1)",
        "java&#x09;script:alert(1)": "java script:alert(1)",
        "&#1;javascript:alert(1)": "javascript:alert(1)",
        "javascript&colon;alert(1)": "javascript:alert(1)",
        "javascript%3Aalert(1)": "javascript%3Aalert(1)",
        "data:text/html,x": "data:text/html,x",
        "file:///etc/passwd": "file:///etc/passwd",
        "vbscript:x": "vbscript:x",
        "javascript&amp;colon;alert(1)": "javascript&colon;alert(1)",
        "file&amp;colon;///x": "file&colon;///x",
        "data&amp;colon;text/html,x": "data&colon;text/html,x",
        "vscode&amp;colon;//x": "vscode&colon;//x",
        "javascript&amp;#58;alert(1)": "javascript&#58;alert(1)",
        "javascript&amp;amp;amp;colon;alert(1)": "javascript&amp;amp;colon;alert(1)",
        "javascript%26colon;alert(1)": "javascript%26colon;alert(1)",
        "javascript%2526colon;alert(1)": "javascript%2526colon;alert(1)",
        "javascript&" + "amp;" * 50 + "colon;alert(1)": "javascript&" + "amp;" * 49 + "colon;alert(1)",
    }

    def test_other_schemes_are_plain_text(self):
        for address, shown in self.REFUSED.items():
            for text in (
                f"[name]({address})", f"[name](<{address}>)", f"![name]({address})",
                f"[name][r]\n\n[r]: {address}\n", f"![name][r]\n\n[r]: {address}\n",
            ):
                with self.subTest(text=text):
                    root = tree(text)
                    self.assertEqual(root.all("a") + root.all("img"), [])
                    self.assertEqual(root.words, f"name ({shown})")
        self.assertEqual(tree("<javascript:alert(1)>").all("a"), [])

    def test_every_written_address_has_an_allowed_scheme(self):
        allowed = ("https://a.b", "mailto:a@b.c", "a/b.py:12", "//a.b/c", "x&amp;y", "x%20y", "HTTPS&colon;//a.b")
        written = 0
        for address in (*self.REFUSED, *allowed):
            for text in (
                f"[n]({address})", f"![n]({address})", f"[n][r]\n\n[r]: {address}", f"![n][r]\n\n[r]: {address}",
                f"<{address}>", f"[r]: {address}", f"[![n]({address})]({address})", f"## [n]({address})", address,
            ):
                for node in tree(text).all():
                    for name in {"href", "src"} & set(node.attrs):
                        written += 1
                        with self.subTest(text=text, name=name):
                            self.assertIn(urlsplit(node.attrs[name]).scheme, ("", "http", "https", "mailto"))
        self.assertGreater(written, len(allowed))

    def test_refused_address_is_shown_once(self):
        for text, shown in (
            ("[guard](guard.py:12)", "guard (guard.py:12)"),
            ("![shot](file:///a/b.png)", "shot (file:///a/b.png)"),
            ("[guard.py:12](guard.py:12)", "guard.py:12"),
            ("[`src:a/b`](src:a/b)", "src:a/b"),
            ("[](guard.py:12)", "guard.py:12"),
            ("[a](x:<b>&amp;)", "a (x:<b>&)"),
            ("[a](file:///\u0457/b)", "a (file:///\u0457/b)"),
        ):
            with self.subTest(text=text):
                root = tree(text)
                self.assertEqual([node.tag for node in root.all() if node.tag not in ("code", "wbr")], ["p"])
                self.assertEqual(root.words, shown)

    def test_address_is_decoded_once(self):
        for source, address in (
            ("https://a.b/?x=1&amp;copy;=2", "https://a.b/?x=1&copy;=2"),
            ("https://a.b/?a=1&timestamp=5;b=2", "https://a.b/?a=1&timestamp=5;b=2"),
            ("https://a.b/?a=1&copy=1&region=eu", "https://a.b/?a=1&copy=1&region=eu"),
        ):
            for text in (f"[n]({source})", f"[n][r]\n\n[r]: {source}", f"<{source}>", source):
                with self.subTest(text=text):
                    (link,) = tree(text).all("a")
                    self.assertEqual(link.attrs["href"], address)
                    self.assertIn(link.text, ("n", address))

    def test_images(self):
        (local,) = tree('![a "b" <c>](img/x.png "t")').all("img")
        self.assertEqual(local.attrs, {"src": "img/x.png", "alt": 'a "b" <c>', "title": "t"})
        for address in ("https://a.b/x.png", "http://a.b/x.png", "//a.b/x.png"):
            root = tree(f"![shot]({address})")
            self.assertEqual(root.all("img"), [])
            self.assertEqual([(a.attrs["href"], a.text) for a in root.all("a")], [(address, "shot")])

    def test_remote_image_in_a_link_does_not_nest_links(self):
        (link,) = tree("[![badge](https://a.b/x.png)](https://c.d)").all("a")
        self.assertEqual((link.attrs["href"], link.text), ("https://c.d", "badge"))

    def test_quotes_never_create_an_attribute(self):
        for text in (
            '```" onx="\ncode\n```',
            "```x\" onx=\"1\ncode\n```",
            "[a](b \"t\\\" onx=\\\"1\")",
            "[a](b '\" onx=\"1')",
            "[a](b \"t&quot; onx=&quot;1\")",
            '[a](<b" onx="1>)',
            "[a](b&quot;onx=&quot;1)",
            '![a" onx="1](<b" onx="1> \'" onx="1\')',
            '![a](<https://x/" onx="1>)',
            'https://a.b/"onx="1',
            '## a" onx="1',
        ):
            with self.subTest(text=text):
                for node in tree(text).all():
                    self.assertLessEqual(
                        set(node.attrs),
                        {"class", "tabindex", "href", "title", "src", "alt", "id", "aria-hidden"},
                    )


if __name__ == "__main__":
    unittest.main()
