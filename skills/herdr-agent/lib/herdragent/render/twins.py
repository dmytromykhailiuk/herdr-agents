from __future__ import annotations

import hashlib
import os
import re
import stat
from datetime import datetime
from pathlib import Path

from .. import core
from ..artifacts import DIRNAME

MAX_BYTES = 512 * 1024
HEAD_BYTES = 4096
REPORT_DIRS = ("research", "reproduction")
SERVICE_DIR = "prompts"
SERVICE_NAME = re.compile(r"(?:brief|prompt|brief-.*|prompt-.*|.*-prompt)\.md", re.DOTALL)


def _session_parts(path):
    """(project directory name, components below .agent-session), or None outside of one."""
    parts = Path(os.path.realpath(path)).parts
    if DIRNAME not in parts:
        return None
    index = parts.index(DIRNAME)
    return parts[index - 1], parts[index + 1:]


def is_report(path) -> bool:
    found = _session_parts(path)
    if found is None:
        return False
    parts = found[1]
    if not parts or not parts[-1].endswith(".md") or any(part.startswith(".") for part in parts):
        return False
    if len(parts) > 2 and parts[1] == SERVICE_DIR:
        return False
    if len(parts) == 4:
        return parts[2] in REPORT_DIRS
    return len(parts) in (2, 3) and not SERVICE_NAME.fullmatch(parts[-1])


def twin_path(path) -> Path:
    return Path(os.path.abspath(path)).with_suffix(".html")


def _meta_tag(name, value):
    return f'<meta name="{name}" content="{value}">'.encode("utf-8")


def _head(path):
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    with open(path, "rb") as f:
        return f.read(HEAD_BYTES)


def _is_foreign(twin):
    from .page import GENERATOR
    if not os.path.lexists(twin):
        return False
    try:
        return _meta_tag("generator", GENERATOR) not in _head(twin)
    except OSError:
        return True


def fresh_twin(path) -> Path | None:
    try:
        from .page import GENERATOR, RENDER_VERSION
        twin = twin_path(path)
        head = _head(twin)
        sha256 = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        expected = (("generator", GENERATOR), ("source-sha256", sha256), ("render-version", RENDER_VERSION))
        return twin if all(_meta_tag(*item) in head for item in expected) else None
    except Exception:
        return None


def render_file(path, *, title=None, project=None) -> Path | None:
    from .page import PageMeta, render_page
    source = Path(os.path.abspath(path))
    twin = twin_path(source)
    with open(source, "rb") as f:
        info = os.fstat(f.fileno())
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        core.log(f"no HTML page for {source}: it is larger than {MAX_BYTES} bytes")
        return None
    if _is_foreign(twin):
        core.log(f"no HTML page for {source}: {twin} exists and was not made by herdr-agent render")
        return None
    task = None
    found = _session_parts(source)
    if found:
        folder, parts = found
        project = project or folder
        if len(parts) > 2 and parts[1] != SERVICE_DIR:
            task = parts[1]
    meta = PageMeta(
        file_name=source.name,
        source=str(source),
        sha256=hashlib.sha256(data).hexdigest(),
        modified=datetime.fromtimestamp(info.st_mtime),
        project=project,
        task=task,
    )
    core.atomic_write(twin, render_page(data.decode("utf-8", "replace"), meta, title), stat.S_IMODE(info.st_mode))
    return twin


def render_missing(directory) -> list[Path]:
    if directory is None:
        return []
    created = []
    root = Path(os.path.abspath(directory))
    for folder in (root, *(root / name for name in REPORT_DIRS)):
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for name in names:
            path = folder / name
            try:
                if not is_report(path) or not path.is_file() or fresh_twin(path):
                    continue
                twin = render_file(path)
            except Exception as e:
                core.log(f"no HTML page for {path}: {e!r}")
                continue
            if twin:
                created.append(twin)
    return created
