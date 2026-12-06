import os
import re
import subprocess
import time
from pathlib import Path

from . import core, worktree
from .trust import git_toplevel

DIRNAME = ".agent-session"
EXCLUDE_LINE = f"{DIRNAME}/"
ENV_DIR = "HERDR_ARTIFACTS_DIR"

PLAN, FIX_TASKS = "plan", "fix-tasks"

FORMAT_FOR = {
    ("planner", "approved"): PLAN,
    ("verify", "fixes_needed"): FIX_TASKS,
    ("review", "fixes_needed"): FIX_TASKS,
}

SECTIONS = {
    PLAN: ("Context", "Decisions", "Tasks", "Verification", "Risks"),
    FIX_TASKS: ("Context", "Tasks", "Verification"),
}
OPTIONAL_SECTIONS = ("Mockups", "Open questions")

TASK_FIELDS = ("Repo", "Files", "Depends on", "Model/effort", "Steps", "Acceptance")
TASK_FIELDS_BY_FORMAT = {
    PLAN: TASK_FIELDS,
    FIX_TASKS: TASK_FIELDS + ("Source finding",),
}

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_TASK_HEADING = re.compile(r"^T\d+\b")
_FENCE = re.compile(r"^\s*(```|~~~)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def base_dir(cwd):
    top = git_toplevel(str(cwd))
    if not top:
        return Path(os.path.realpath(cwd))
    return Path(worktree.main_root_of(top) or top)


def _check_id(value, what):
    if not value or not _SAFE_ID.match(value) or value in (".", ".."):
        raise core.CliError(f"invalid {what}: {value!r}", core.EXIT_USAGE)
    return value


def root_sid(env=None):
    e = env if env is not None else os.environ
    return e.get("HERDR_ROOT_SESSION_ID") or e.get("CLAUDE_CODE_SESSION_ID") or ""


def root_dir(cwd, root_sid):
    return base_dir(cwd) / DIRNAME / _check_id(root_sid, "root session id")


def slugify(text):
    slug = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:60].strip("-")
    return slug or "task"


def task_dir(slug, cwd=None, root_session_id=None, env=None, create=True):
    sid = root_session_id or root_sid(env)
    base = cwd or os.getcwd()
    path = root_dir(base, sid) / _check_id(slugify(slug), "task slug")
    if create:
        path.mkdir(parents=True, exist_ok=True)
        ensure_excluded(base)
    return path


def current_dir(env=None):
    value = (env if env is not None else os.environ).get(ENV_DIR)
    return Path(value) if value else None


def _exclude_file(repo):
    top = git_toplevel(str(repo))
    if not top:
        return None
    try:
        p = subprocess.run(["git", "-C", top, "rev-parse", "--git-path", "info/exclude"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    rel = p.stdout.strip()
    if p.returncode != 0 or not rel:
        return None
    return Path(rel) if os.path.isabs(rel) else Path(top) / rel


def _is_excluded(lines):
    accepted = {DIRNAME, EXCLUDE_LINE, f"/{DIRNAME}", f"/{EXCLUDE_LINE}"}
    return any(line.strip() in accepted for line in lines)


def ensure_excluded(repo):
    path = _exclude_file(repo)
    if path is None:
        return False
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
    except OSError:
        return False
    if _is_excluded(text.splitlines()):
        return False
    prefix = "" if not text or text.endswith("\n") else "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"{prefix}{EXCLUDE_LINE}\n")
    return True


def is_inside(path, root):
    real = os.path.realpath(path)
    base = os.path.realpath(root)
    return real == base or real.startswith(base.rstrip(os.sep) + os.sep)


def old_session_dirs(cwd, older_than_s, now=None):
    parent = base_dir(cwd) / DIRNAME
    if not parent.is_dir():
        return []
    cutoff = (now if now is not None else time.time()) - older_than_s
    found = []
    for d in sorted(parent.iterdir()):
        if d.is_dir() and not d.is_symlink() and _newest_mtime(d) < cutoff:
            found.append(d)
    return found


def _newest_mtime(d):
    newest = d.stat().st_mtime
    for dirpath, _dirs, files in os.walk(d):
        for name in files:
            try:
                newest = max(newest, os.lstat(os.path.join(dirpath, name)).st_mtime)
            except OSError:
                pass
    return newest


def format_for(kind, status):
    return FORMAT_FOR.get((kind, status))


def _norm(title):
    return re.sub(r"\s+", " ", title.replace("`", "").strip()).lower()


def _field_name(line):
    text = re.sub(r"[*_`]", "", line).strip()
    text = re.sub(r"^[-+]\s*", "", text)
    head, sep, _ = text.partition(":")
    return _norm(head) if sep else None


def parse_headings(text):
    headings, in_fence = [], False
    for lineno, line in enumerate(text.splitlines(), 1):
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _HEADING.match(line)
        if m:
            headings.append((len(m.group(1)), m.group(2), lineno))
    return headings


def _tasks(text):
    lines = text.splitlines()
    tasks, current, in_tasks, in_fence = [], None, False, False
    for line in lines:
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _HEADING.match(line)
        if m:
            level, title = len(m.group(1)), m.group(2).strip()
            if level <= 2:
                in_tasks = level == 2 and _norm(title) == "tasks"
                current = None
            elif level == 3 and in_tasks and _TASK_HEADING.match(title):
                current = (title, set())
                tasks.append(current)
            elif level == 3:
                current = None
            continue
        if current is not None:
            name = _field_name(line)
            if name:
                current[1].add(name)
    return tasks


def validate_text(text, fmt):
    if fmt not in SECTIONS:
        raise ValueError(f"unknown format: {fmt}")
    problems = []
    headings = parse_headings(text)
    if not any(level == 1 for level, _, _ in headings):
        problems.append("missing a '# <title>' heading")
    present = {_norm(title) for level, title, _ in headings if level == 2}
    for section in SECTIONS[fmt]:
        if _norm(section) not in present:
            problems.append(f"missing section '## {section}'")
    if _norm("Tasks") in present:
        tasks = _tasks(text)
        if not tasks:
            problems.append("section '## Tasks' has no '### T<n>' task")
        for title, fields in tasks:
            missing = [f for f in TASK_FIELDS_BY_FORMAT[fmt] if _norm(f) not in fields]
            if missing:
                problems.append(f"task '{title}' is missing fields: {', '.join(missing)}")
    return problems


def validate_file(path, fmt):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return [f"cannot read {path}: {e}"]
    return validate_text(text, fmt)
