import json
import os
import re
import subprocess

from . import core

STATE_DIR_ENV = "AGENT_WORKTREE_STATE_DIR"
WORKTREES = ".worktrees"
SESSION_DIRNAME = ".agent-session"

_SAFE_SID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _git(path, *args):
    try:
        p = subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p


def _existing_dir(path):
    p = path
    while p and not os.path.isdir(p):
        parent = os.path.dirname(p)
        if parent == p:
            return None
        p = parent
    return p


def _first_worktree(real):
    p = _git(real, "worktree", "list", "--porcelain")
    if p is None or p.returncode != 0:
        return None
    for block in p.stdout.split("\n\n"):
        lines = block.splitlines()
        if not lines or not lines[0].startswith("worktree "):
            continue
        if "bare" in lines[1:]:
            continue
        return lines[0][len("worktree "):].strip()
    return None


def main_root_of(path):
    """The main checkout of the repository containing path, as a realpath; None outside git.
    Main checkouts, submodules and --separate-git-dir repos are their own toplevel; a linked
    worktree maps to the first non-bare entry of `git worktree list --porcelain`."""
    real = _existing_dir(os.path.realpath(os.path.expanduser(path)))
    if not real:
        return None
    p = _git(real, "rev-parse", "--show-toplevel", "--git-dir", "--git-common-dir")
    if p is None or p.returncode != 0:
        return None
    parts = p.stdout.splitlines()
    if len(parts) != 3 or not all(parts):
        return None
    top, git_dir, common = (os.path.realpath(os.path.join(real, x)) for x in parts)
    if git_dir == common:
        return top
    first = _first_worktree(real)
    if first:
        return os.path.realpath(first)
    if os.path.basename(common) == ".git":
        return os.path.dirname(common)
    return top


def state_dir(env=None):
    e = env if env is not None else os.environ
    if e.get(STATE_DIR_ENV):
        return os.path.expanduser(e[STATE_DIR_ENV])
    base = e.get("XDG_STATE_HOME")
    base = os.path.expanduser(base) if base else os.path.join(str(core.home()), ".local", "state")
    return os.path.join(base, "agent-worktree")


def load_state(root_sid, env=None):
    """The active agent-worktree state of the root session, or None when it is missing,
    unreadable, finished or not the expected shape."""
    if not root_sid or not _SAFE_SID.match(root_sid):
        return None
    path = os.path.join(state_dir(env), "sessions", f"{root_sid}.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("status") != "active":
        return None
    if not isinstance(data.get("repos"), list):
        return None
    return data


def task_autonomy(root_sid, env=None):
    from .autonomy import INTERACTIVE, normalize
    state = load_state(root_sid, env)
    if state is None:
        return INTERACTIVE
    return normalize(state.get("autonomy"))


def _inside(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _is_ignored(main_root, rel):
    if rel == ".":
        return False
    p = _git(main_root, "check-ignore", "-q", "--", rel)
    return p is not None and p.returncode == 0


def _entry(real, repo):
    main = repo.get("main_root")
    wt = repo.get("worktree")
    if not isinstance(main, str) or not isinstance(wt, str) or not main or not wt:
        return None
    if not os.path.isabs(main) or not os.path.isabs(wt):
        return None
    main = os.path.realpath(main)
    if not _inside(real, main):
        return None
    return main, wt


def _belongs(cwd_root, main, wt):
    return cwd_root is not None and (cwd_root == main or _inside(cwd_root, os.path.realpath(wt)))


def redirect(cwd, root_sid, env=None):
    """The matching directory inside the task worktree when cwd lies in the main checkout of
    an active repo of the root session's agent-worktree state; otherwise cwd unchanged.
    A cwd inside an independent nested repo or a submodule is left unchanged. A subdirectory
    missing in the worktree falls back to the worktree root."""
    try:
        state = load_state(root_sid, env)
        if state is None:
            return cwd
        real = os.path.realpath(os.path.expanduser(cwd))
        best = None
        cwd_root = False
        for repo in state["repos"]:
            if not isinstance(repo, dict):
                continue
            found = _entry(real, repo)
            if not found:
                continue
            if cwd_root is False:
                cwd_root = main_root_of(real)
            if _belongs(cwd_root, found[0], found[1]) and (best is None or len(found[0]) > len(best[0])):
                best = found
        if best is None:
            return cwd
        main, wt = best
        if (_inside(real, os.path.join(main, WORKTREES)) or _inside(real, os.path.join(main, ".git"))
                or SESSION_DIRNAME in os.path.relpath(real, main).split(os.sep) or not os.path.isdir(wt)):
            return cwd
        rel = os.path.relpath(real, main)
        if _is_ignored(main, rel):
            return cwd
        target = os.path.join(wt, rel) if rel != "." else wt
        return target if os.path.isdir(target) else wt
    except Exception as e:
        core.log(f"worktree redirect failed: {e!r}")
        return cwd
