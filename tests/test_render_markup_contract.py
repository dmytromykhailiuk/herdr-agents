import hashlib
import re
import sys
import unittest
from collections import Counter
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import LIB  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent.render.page import PageMeta, render_page  # noqa: E402

TOKEN_CLASSES = frozenset(f"tk-{name}" for name in "cksnftavidh")
PRODUCED_TOKENS = frozenset(f"tk-{name}" for name in "kstaidh")
CLASSES_WITHOUT_STYLE = frozenset()
MISSING_TARGET = "-"
VOID = frozenset({"br", "hr", "img", "input", "meta", "link", "wbr"})

REPORT = """# Markup contract

Intro with a path `skills/herdr-agent/lib/page.py`, **bold**, ~~old~~ and a [task link](#t1).

## Repeated

### T1 Parser

**Files:** `a/b/c.py`
**Note:** first line

- **Repo:** `/work/repo`
- **Steps:**
  1. One
  2. Two
- **Acceptance:** done

#### Details

| Name | Path | Note |
|---|---|---|
| a | `dir/file.py` | [docs](https://example.test) |

## Repeated

- [x] finished
- [ ] open

> Quoted <b>raw</b> text.

```ts
// comment
const total: number = sum(1, "two");
```

```python
@cached
def run(value: int) -> str:
    return f"{value}"
```

```json
{"name": "report", "count": 2, "ok": true}
```

```html
<!-- note -->
<a href="#x">link</a>
```

```diff
@@ -1,2 +1,2 @@
-old
+new
 same
```

```
plain block
```
"""


class Node:
    def __init__(self, tag, attrs=(), parent=None):
        self.tag = tag
        self.attrs = dict(attrs)
        self.parent = parent
        self.children = []
        self.text = ""

    @property
    def classes(self):
        return (self.attrs.get("class") or "").split()

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()


class Page(HTMLParser):
    def __init__(self, markup):
        super().__init__(convert_charrefs=True)
        self.root = self.node = Node("root")
        self.feed(markup)
        self.close()
        if self.node is not self.root:
            raise AssertionError(f"unclosed <{self.node.tag}>")

    def handle_starttag(self, tag, attrs):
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
        self.node.text += data


def css_rules(css):
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    return [(selector.strip(), body) for selector, body in re.findall(r"([^{};]+)\{([^{}]*)\}", css)]


def styled_classes(css):
    return {name for selector, _ in css_rules(css) for name in re.findall(r"\.([A-Za-z_][\w-]*)", selector)}


class MarkupContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        meta = PageMeta(
            file_name="plan.md",
            source="/work/slug/plan.md",
            sha256=hashlib.sha256(REPORT.encode("utf-8")).hexdigest(),
            modified=datetime(2026, 12, 25, 14, 32),
            project="project",
            task="slug",
        )
        cls.nodes = list(Page(render_page(REPORT, meta)).root.walk())
        cls.css = "".join(node.text for node in cls.nodes if node.tag == "style")

    def tagged(self, tag):
        return [node for node in self.nodes if node.tag == tag]

    def content(self):
        (main,) = self.tagged("main")
        (toc,) = [node for node in self.nodes if node.attrs.get("id") == "toc"]
        return [*main.walk(), *toc.walk()]

    def used_classes(self):
        return {name for node in self.content() for name in node.classes}

    def test_document_produces_every_structure_of_the_contract(self):
        for tag in ("h1", "h2", "h3", "h4", "table", "blockquote", "wbr"):
            with self.subTest(tag=tag):
                self.assertTrue(self.tagged(tag))
        self.assertEqual(
            {"anchor", "task-id", "fields", "table", "code", "toc-list"} - self.used_classes(), set()
        )
        self.assertEqual(
            [node.text for node in self.tagged("figcaption")], ["ts", "python", "json", "html", "diff"]
        )
        self.assertEqual(len([node for node in self.content() if "code" in node.classes]), 6)
        boxes = [node for node in self.tagged("input") if "disabled" in node.attrs]
        self.assertEqual(["checked" in node.attrs for node in boxes], [True, False])
        ids = {node.attrs.get("id") for node in self.nodes}
        self.assertLessEqual({"repeated", "repeated-2", "t1"}, ids)

    def test_every_class_has_a_selector(self):
        used = self.used_classes()
        styled = styled_classes(self.css)
        self.assertEqual(used - styled - CLASSES_WITHOUT_STYLE, set())
        self.assertEqual(CLASSES_WITHOUT_STYLE - (used - styled), set(), "stale exception")

    def test_every_token_class_of_the_contract_has_a_colour(self):
        coloured = {
            name
            for selector, body in css_rules(self.css)
            if re.search(r"(?<![\w-])color\s*:", body)
            for name in re.findall(r"\.(tk-[\w-]+)", selector)
        }
        self.assertEqual(TOKEN_CLASSES - coloured, set())

    def test_document_produces_tokens_known_to_the_contract(self):
        produced = {name for name in self.used_classes() if name.startswith("tk-")}
        self.assertEqual(PRODUCED_TOKENS - produced, set())
        self.assertEqual(produced - TOKEN_CLASSES, set())

    def test_ids_are_unique(self):
        counts = Counter(node.attrs["id"] for node in self.nodes if "id" in node.attrs)
        self.assertEqual([name for name, count in counts.items() if count > 1], [])

    def test_every_reference_has_its_target(self):
        ids = {node.attrs["id"] for node in self.nodes if "id" in node.attrs}
        links = [node.attrs["href"][1:] for node in self.tagged("a") if node.attrs.get("href", "").startswith("#")]
        self.assertIn(MISSING_TARGET, links)
        self.assertNotIn(MISSING_TARGET, ids)
        self.assertEqual(set(links) - ids - {MISSING_TARGET}, set())
        for attribute, tag in (("for", "label"), ("aria-labelledby", None)):
            targets = {
                name
                for node in self.nodes
                if tag in (None, node.tag)
                for name in node.attrs.get(attribute, "").split()
            }
            with self.subTest(attribute=attribute):
                self.assertEqual(targets - ids, set())

    def test_every_css_variable_is_defined_or_has_a_fallback(self):
        defined = {
            name for _, body in css_rules(self.css) for name in re.findall(r"(?<![\w-])(--[\w-]+)\s*:", body)
        }
        required = set(re.findall(r"var\(\s*(--[\w-]+)\s*\)", self.css))
        self.assertTrue(required)
        self.assertEqual(required - defined, set())


if __name__ == "__main__":
    unittest.main()
