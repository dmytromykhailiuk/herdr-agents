from __future__ import annotations

import html
import json
import re
import unicodedata
from dataclasses import dataclass
from html.entities import html5
from pathlib import Path
from urllib.parse import quote, unquote

from .highlight import highlight, label
from .vendor.mistune import HTMLRenderer, create_markdown
from .vendor.mistune.helpers import parse_link_href, unescape_char
from .vendor.mistune.plugins.formatting import strikethrough
from .vendor.mistune.plugins.table import table, table_in_list, table_in_quote
from .vendor.mistune.plugins.task_lists import task_lists
from .vendor.mistune.plugins.url import parse_url_link, url
from .vendor.mistune.util import striptags, unikey

LABELS = json.loads((Path(__file__).parent / "assets" / "labels.json").read_text(encoding="utf-8"))
RESERVED_IDS = ("top", "content", "toc", "toc-title", "theme")
LINK_SCHEMES = ("http", "https", "mailto")
URL_SAFE = ":/?#@!$&()*+,;=%"
MAX_DECODINGS = 8
BLANK_LINES = "__blank_line_starts__"
CYRILLIC_SHARE = 0.3

BR_LINE = r"^ {0,3}<[bB][rR][ \t]*/?>[^\n]*$"
BR_TAG = re.compile(r"<br\s*/?>", re.IGNORECASE)
ESCAPED_BR = re.compile(r"&lt;br\s*/?&gt;", re.IGNORECASE)
BARE_URL = r"""https?://[^\s<]+[^<.,:;"')\]\s*_~!?]"""
LINK_TAG = re.compile(r"</?a\b[^>]*>")
IMAGE_TAG = re.compile(r'<img\b[^>]*? alt="([^"]*)"[^>]*>')
TASK_HEADING = re.compile(r"(T\d+)(?=\s|$)")
INNER_SLASH = re.compile(r"(?<=[\s\S])/(?=[^\s/])")
LETTER = re.compile(r"[^\W\d_]")
CYRILLIC = re.compile("[\u0400-\u04ff]")
CHARACTER_REFERENCE = re.compile(r"&(#[0-9]{1,7};|#[xX][0-9a-fA-F]{1,6};|[A-Za-z][A-Za-z0-9]{1,31};)")
LINE_LABEL = re.compile(
    r"(?:(?P<plain>[^\W\d_])[^.:\n]{0,39}:"
    r"|(?P<mark>\*\*|__)(?P<bold>[^\W\d_])[^.:*\n]{0,39}(?::(?P=mark)|(?P=mark):))[^\S\n]"
)


@dataclass(frozen=True)
class TocItem:
    level: int
    id: str
    html: str


@dataclass(frozen=True)
class Document:
    title: str | None
    title_html: str | None
    body: str
    toc: tuple[TocItem, ...]
    lang: str


def _escape(text):
    return html.escape(text, quote=False)


def _decode(text):
    # mistune's unescape also decodes the start of an unknown name: "&timestamp=5;" becomes a multiplication sign.
    return CHARACTER_REFERENCE.sub(
        lambda ref: html.unescape(ref[0]) if ref[1][0] == "#" or ref[1] in html5 else ref[0], text
    )


def _plain(markup):
    return " ".join(html.unescape(striptags(markup.replace("<br>", " "))).split())


def _raw_text(tokens):
    return "".join(token.get("raw") or _raw_text(token.get("children", ())) for token in tokens)


def _scheme(address):
    head = re.split(r"[/?#]", re.sub(r"[\x00-\x20]", "", unquote(address)), maxsplit=1)[0]
    return head.split(":", 1)[0].lower() if ":" in head else ""


def _is_allowed(address):
    for _ in range(MAX_DECODINGS):
        scheme = _scheme(address)
        if scheme and scheme not in LINK_SCHEMES:
            return False
        decoded = html.unescape(unquote(address))
        if decoded == address:
            return True
        address = decoded
    return False


def _attributes(**values):
    return "".join(f' {name}="{html.escape(value)}"' for name, value in values.items() if value)


class ReportRenderer(HTMLRenderer):
    def __init__(self):
        super().__init__()
        self.title = None
        self.title_html = None
        self.toc = []
        self.ids = set(RESERVED_IDS)
        self.repeats = {}
        self.letters = 0
        self.cyrillic = 0

    @property
    def lang(self):
        return "uk" if self.cyrillic > self.letters * CYRILLIC_SHARE else "en"

    def _count(self, text):
        self.letters += len(LETTER.findall(text))
        self.cyrillic += len(CYRILLIC.findall(text))

    def _unique_id(self, text):
        base = "".join(
            "-" if char.isspace() else char
            for char in unicodedata.normalize("NFC", text.lower())
            if char.isalpha() or char.isdecimal() or char.isspace() or char in "-_"
        )
        if not base.strip("-"):
            base = "section"
        name = base
        while name in self.ids:
            self.repeats[base] = self.repeats.get(base, 1) + 1
            name = f"{base}-{self.repeats[base]}"
        self.ids.add(name)
        return name

    def render_token(self, token, state):
        if token["type"] == "list" and not token["attrs"]["ordered"]:
            if all(self._is_field(item) for item in token["children"]):
                items = "".join(self._field(item, state) for item in token["children"])
                return f'<ul class="fields">\n{items}</ul>\n'
        return super().render_token(token, state)

    def _is_field(self, item):
        if item["type"] != "list_item" or not item["children"]:
            return False
        inline = item["children"][0].get("children")
        if item["children"][0]["type"] not in ("paragraph", "block_text") or not inline:
            return False
        name = _raw_text(inline[:1]).strip()
        return inline[0]["type"] == "strong" and name.endswith(":") and len(name) > 1

    def _field(self, item, state):
        first, *blocks = item["children"]
        name = self.render_token(first["children"][0], state)
        value = self.render_tokens(first["children"][1:], state).strip()
        if value and first["type"] == "paragraph":
            value = self.paragraph(value)
        value += self.render_tokens(blocks, state)
        return f"<li>{name}<div>{value.strip()}</div></li>\n"

    def text(self, text):
        self._count(text)
        return _escape(_decode(text))

    def inline_html(self, markup):
        if BR_TAG.fullmatch(markup):
            return "<br>"
        self._count(markup)
        return _escape(markup)

    def block_html(self, markup):
        self._count(markup)
        return "<p>" + ESCAPED_BR.sub("<br>", _escape(markup.strip())) + "</p>\n"

    def linebreak(self):
        return "<br>\n"

    def thematic_break(self):
        return "<hr>\n"

    def heading(self, text, level, title=False):
        plain = _plain(text)
        if title and plain:
            self.title = plain
            self.title_html = text
            return ""
        task = TASK_HEADING.match(text) if level == 3 else None
        name = self._unique_id(task.group(1) if task else plain)
        if level in (2, 3):
            entry = IMAGE_TAG.sub(r"\1", LINK_TAG.sub("", text)).replace("<br>", " ")
            self.toc.append(TocItem(level, name, entry))
        if task:
            text = f'<span class="task-id">{task.group(1)}</span>{text[task.end():]}'
        if level > 1:
            text = f'<a class="anchor" href="#{name}" aria-hidden="true" tabindex="-1">#</a>{text}'
        return f'<h{level} id="{name}">{text}</h{level}>\n'

    def codespan(self, text):
        return "<code>" + INNER_SLASH.sub("/<wbr>", _escape(text)) + "</code>"

    def block_code(self, code, info=None):
        info = info or ""
        name = label(info)
        caption = f"<figcaption>{_escape(name)}</figcaption>" if name else ""
        content = highlight(code[:-1] if code.endswith("\n") else code, info)
        return f'<figure class="code">{caption}<pre tabindex="0"><code>{content}</code></pre></figure>\n'

    def link(self, text, url, title=None):
        text = LINK_TAG.sub("", text)
        address = quote(url, safe=URL_SAFE)
        if not address:
            return text
        if not _is_allowed(address):
            shown = _escape(url)
            if not text or _plain(text) == " ".join(url.split()):
                return text or shown
            return f"{text} ({shown})"
        return f"<a{_attributes(href=address, title=_decode(title or ''))}>{text or _escape(url)}</a>"

    def image(self, text, url, title=None):
        alt = _plain(text)
        address = quote(url, safe=URL_SAFE)
        if not address or _scheme(address) or address.startswith("//") or not _is_allowed(address):
            return self.link(_escape(alt), url, title)
        return f'<img src="{html.escape(address)}" alt="{html.escape(alt)}"{_attributes(title=_decode(title or ""))}>'

    def table(self, text):
        name = html.escape(LABELS["table"])
        return (
            f'<div class="table" role="region" aria-label="{name}" tabindex="0">'
            f"<table>\n{text}</table></div>\n"
        )

    def task_list_item(self, text, checked=False):
        name = html.escape(LABELS["checked" if checked else "unchecked"])
        state = " checked" if checked else ""
        return f'<li><input type="checkbox" disabled{state} aria-label="{name}"> {text}</li>\n'


def _parse_br_line(block, match, state):
    end = state.find_line_end()
    state.add_paragraph(state.get_text(end))
    return end


def _br_line(md):
    block = md.block
    block.register("br_line", BR_LINE, _parse_br_line, before="raw_html")
    for rules in (block.list_rules, block.block_quote_rules):
        block.insert_rule(rules, "br_line", before="raw_html")


def _keep_address(state):
    token = state.tokens[-1]
    if "_autolink" in token:
        token["attrs"]["url"] = _decode(token["children"][0]["raw"])


def _parse_bare_url(inline, match, state):
    end = parse_url_link(inline, match, state)
    _keep_address(state)
    return end


def _parse_auto_link(inline, match, state):
    if _scheme(match.group()[1:-1]) in LINK_SCHEMES:
        end = inline.parse_auto_link(match, state)
        _keep_address(state)
        return end
    inline.process_text(match.group(), state, parse_emphasis=False)
    return match.end()


def _parse_link_close(inline, match, state):
    end = inline.parse_link_close(match, state)
    token = state.tokens[-1]
    if token["type"] in ("link", "image") and "label" not in token:
        href, _ = parse_link_href(state.src, match.end() + 1, max_nested_level=inline.max_nested_level)
        token["attrs"]["url"] = _decode(unescape_char(href))
    return end


def _links(md):
    url(md)
    md.inline.register("url_link", BARE_URL, _parse_bare_url)
    md.inline.register("auto_link", None, _parse_auto_link)
    md.inline.register("link_close", None, _parse_link_close)


def _parse_softbreak(inline, match, state):
    label_line = LINE_LABEL.match(state.src, match.end()) if state.env.get("label_lines") else None
    after_br = state.tokens and BR_TAG.fullmatch(state.tokens[-1].get("raw", ""))
    starts_line = label_line and not after_br and (label_line["plain"] or label_line["bold"]).isupper()
    state.append_token({"type": "linebreak" if starts_line else "softbreak"})
    return match.end()


def _label_lines(md):
    md.inline.register("softbreak", None, _parse_softbreak)


def _parse_definition(block, match, state):
    last = state.last_token()
    in_paragraph = last and last["type"] == "paragraph"
    references = state.env["ref_links"]
    key = unikey(match["reflink_1"])
    first = key not in references
    # mistune caches the blank lines of one source only; nested sources evict each other and the scan goes quadratic.
    if hasattr(state, "blank_lines"):
        state.env[BLANK_LINES] = state.blank_lines
    end = block.parse_ref_link(match, state)
    state.blank_lines = state.env.get(BLANK_LINES)
    if not end or in_paragraph:
        return end
    if first:
        href, _ = parse_link_href(state.src, match.end(), block=True, max_nested_level=block.max_nested_level)
        references[key]["url"] = _decode(unescape_char(href))
    source = state.src[match.start():end].strip()
    state.append_token({"type": "definition", "key": key, "first": first, "source": source})
    return end


def _parse_text(md, tokens, env, used):
    for token in tokens:
        if "text" in token:
            in_paragraph = token["type"] in ("paragraph", "block_text")
            text = token.pop("text").strip(" \r\n\t\f")
            token["children"] = md.inline(text, {**env, "label_lines": in_paragraph})
        if "ref" in token:
            used.add(token["ref"])
        _parse_text(md, token.get("children", ()), env, used)


def _show_unused(md, tokens, used, tight=False):
    shown = []
    after_definition = False
    for token in tokens:
        is_definition = token["type"] == "definition"
        if is_definition:
            if token["first"] and token["key"] in used:
                continue
            children = md.inline(token["source"], {"ref_links": {}, "label_lines": True})
            token = {"type": "block_text" if tight else "paragraph", "children": children}
        elif token["type"] in ("list", "list_item", "task_list_item", "block_quote"):
            _show_unused(md, token["children"], used, token.get("tight", tight and token["type"] != "block_quote"))
        if after_definition and token["type"] == shown[-1]["type"]:
            shown[-1]["children"] += [{"type": "linebreak"}, *token["children"]]
        else:
            shown.append(token)
        after_definition = is_definition
    tokens[:] = shown


def _resolve_definitions(md, state):
    used = set()
    _parse_text(md, state.tokens, state.env, used)
    _show_unused(md, state.tokens, used)


def _definitions(md):
    md.block.register("ref_link", None, _parse_definition)
    md.before_render_hooks.append(_resolve_definitions)


def _mark_title(md, state):
    for token in state.tokens:
        if token["type"] == "heading" and token["attrs"]["level"] == 1 and token["text"].strip():
            token["attrs"]["title"] = True
            return


def _title(md):
    md.before_render_hooks.append(_mark_title)


def convert(text: str) -> Document:
    renderer = ReportRenderer()
    markdown = create_markdown(
        escape=True,
        renderer=renderer,
        plugins=[
            table, table_in_list, table_in_quote, strikethrough, task_lists, _links, _br_line, _label_lines, _title,
            _definitions,
        ],
    )
    body = markdown(text.removeprefix("\ufeff").replace("\0", "\ufffd"))
    return Document(
        title=renderer.title,
        title_html=renderer.title_html,
        body=body,
        toc=tuple(renderer.toc),
        lang=renderer.lang,
    )
