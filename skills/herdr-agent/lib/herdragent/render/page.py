from __future__ import annotations

import hashlib
import html
import re
from base64 import b64encode
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .markdown import LABELS, convert

GENERATOR = "herdr-agents render"
RENDER_VERSION = "1"

ASSETS = Path(__file__).parent / "assets"
TEMPLATE = (ASSETS / "report.html").read_text(encoding="utf-8")
CSS = (ASSETS / "report.css").read_text(encoding="utf-8")
SCRIPT = (ASSETS / "theme.js").read_text(encoding="utf-8")
SCRIPT_HASH = b64encode(hashlib.sha256(SCRIPT.encode("utf-8")).digest()).decode("ascii")
CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data: file:; "
    f"script-src 'sha256-{SCRIPT_HASH}'; base-uri 'none'; form-action 'none'"
)
MARKER = re.compile(r"\{\{#(?P<section>\w+)\}\}(?P<inner>.*?)\{\{/(?P=section)\}\}|\{\{(?P<name>\w+)\}\}", re.DOTALL)
MIN_TOC_ITEMS = 2


@dataclass(frozen=True)
class PageMeta:
    file_name: str
    source: str
    sha256: str
    modified: datetime
    project: str | None = None
    task: str | None = None


def _fill(template, values):
    def replace(match):
        if match["section"]:
            return _fill(match["inner"], values) if values[match["section"]] else ""
        return values[match["name"]]

    return MARKER.sub(replace, template)


def _toc(items):
    if len(items) < MIN_TOC_ITEMS:
        return ""
    groups = []
    for item in items:
        link = f'<a href="#{item.id}">{item.html}</a>'
        if item.level == 3 and groups and groups[-1][0] == 2:
            groups[-1][2].append(link)
        else:
            groups.append((item.level, link, []))
    lines = []
    for _, link, children in groups:
        nested = "".join(f"<li>{child}</li>\n" for child in children)
        lines.append(f"<li>{link}\n<ul>\n{nested}</ul></li>\n" if nested else f"<li>{link}</li>\n")
    return "".join(lines)


def render_page(text: str, meta: PageMeta, title: str | None = None) -> str:
    document = convert(text)
    heading = html.escape(title) if title else document.title_html or html.escape(meta.file_name)
    plain_title = title or document.title or meta.file_name
    page_title = plain_title if plain_title == meta.file_name else f"{plain_title} \u00b7 {meta.file_name}"
    body = document.body
    if title and document.title and document.title != title:
        body = f"<h1>{document.title_html}</h1>\n{body}"
    toc = _toc(document.toc)
    modified = meta.modified.astimezone()
    month = LABELS["months"][modified.month - 1]
    return _fill(TEMPLATE, {
        "csp": CSP,
        "generator": GENERATOR,
        "sha256": html.escape(meta.sha256),
        "render_version": RENDER_VERSION,
        "page_title": html.escape(page_title),
        "css": CSS,
        "script": SCRIPT,
        "layout_class": "layout" if toc else "layout no-toc",
        "toc": toc,
        "lang": document.lang,
        "heading": heading,
        "file_name": html.escape(meta.file_name),
        "project": html.escape(meta.project or ""),
        "task": html.escape(meta.task or ""),
        "datetime": modified.strftime("%Y-%m-%dT%H:%M"),
        "date": f"{modified.day} {month} {modified.year}, {modified:%H:%M}",
        "source": html.escape(meta.source),
        "body": body,
    })
