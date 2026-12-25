import datetime as dt
import fcntl
import glob
import json
import os
import re
import shlex
import subprocess
import sys
import time

from . import core, launches
from .core import EXIT_API_ERROR, EXIT_BLOCKED, EXIT_DEAD, EXIT_ERR, EXIT_NORESULT, EXIT_OK, EXIT_TIMEOUT, die, log
from .trust import claude_invocation

STATUS_EXIT = {
    "done": EXIT_OK,
    "blocked": EXIT_BLOCKED,
    "timeout": EXIT_TIMEOUT,
    "dead": EXIT_DEAD,
    "no_result": EXIT_NORESULT,
    "api_error": EXIT_API_ERROR,
    "error": EXIT_ERR,
    "busy": EXIT_ERR,
}

DONE_FILE = "done.json"

API_ERROR_PREFIX = "API Error:"
CONTINUE_PROMPT = ("continue (your previous turn was cut off by an API error: pick up where you "
                   "stopped and finish with your final report)")

SWITCH_FILE = "switching.json"
SWITCH_STALE_S = 600
TREE_SWITCH_DIR = "switching"
TREE_SWITCH_STALE_S = 10800
META_LOCK_FILE = "meta.lock"
SWITCH_PROMPTS = {
    "working": ("The session was relaunched on another Claude profile ({target}). Your in-flight turn and "
                "background jobs were lost. Continue the task from where you stopped and finish with the full "
                "final report your task asks for; for live sub-agents listed in the session context, run "
                "herdr-agent wait <id> --close again."),
    "blocked": ("The session was relaunched on another Claude profile ({target}). Your pending question or "
                "dialog was lost; ask it again and wait for the answer. For live sub-agents listed in the session "
                "context, run herdr-agent wait <id> --close again in the background."),
    "idle": ("The session was relaunched on another Claude profile ({target}). Do not continue on your own: if "
             "you were waiting for the user, keep waiting; run herdr-agent wait <id> --close again in the background for "
             "live sub-agents listed in the session context."),
    "api_error": ("The session was relaunched on another Claude profile ({target}). An API error cut off your last "
                  "turn; continue it from where you stopped. If you were waiting for the user's answer before that, "
                  "ask the question again and wait for the answer. For live sub-agents listed in the session context, "
                  "run herdr-agent wait <id> --close again in the background."),
}


def cli_ref():
    return shlex.quote(core.CLI_PATH) if core.CLI_PATH else "herdr-agent"


def agent_dir(agent_id):
    return os.path.join(str(core.agent_root()), agent_id)


def load_meta(agent_id):
    path = os.path.join(agent_dir(agent_id), "meta.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        die(f"unknown agent '{agent_id}' (no {path})")


def save_meta(meta):
    meta["updated_at"] = time.time()
    core.atomic_write(os.path.join(agent_dir(meta["id"]), "meta.json"),
                      json.dumps(meta, indent=2, ensure_ascii=False))


def update_meta(agent_id, base=None, **fields):
    """Merge fields into the meta.json on disk, keeping every key other writers set since it was
    read (a relaunch rewrites pane_id and claude_config_dir under a waiting parent). Without a
    readable meta.json, base (when given) is written instead; otherwise nothing is written."""
    path = os.path.join(agent_dir(agent_id), "meta.json")
    try:
        with open(path, encoding="utf-8") as f:
            meta = json.load(f)
        if not isinstance(meta, dict):
            raise ValueError
    except (OSError, ValueError):
        if base is None:
            return None
        meta = dict(base)
    meta.update(fields)
    meta["id"] = agent_id
    meta["updated_at"] = time.time()
    core.atomic_write(path, json.dumps(meta, indent=2, ensure_ascii=False))
    return meta


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OverflowError, ValueError):
        return True
    return True


def switch_marker_path(agent_id):
    return os.path.join(agent_dir(agent_id), SWITCH_FILE)


def write_switching(agent_id, target_config_dir):
    core.atomic_write(switch_marker_path(agent_id), json.dumps({
        "target_config_dir": target_config_dir or "",
        "started_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "by_pid": os.getpid(),
    }, indent=2))


def clear_switching(agent_id):
    try:
        os.unlink(switch_marker_path(agent_id))
    except FileNotFoundError:
        pass


def switching(agent_id):
    """True while `switch-profile` relaunches the agent: its marker is younger than SWITCH_STALE_S
    and the switching process is alive. The agent then counts as alive even with no Herdr agent."""
    if not agent_id:
        return False
    try:
        with open(switch_marker_path(agent_id), encoding="utf-8") as f:
            doc = json.load(f)
        started = dt.datetime.fromisoformat(str(doc["started_at"]).replace("Z", "+00:00"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False
    if started.tzinfo is None:
        started = started.replace(tzinfo=dt.timezone.utc)
    age = time.time() - started.timestamp()
    if age > SWITCH_STALE_S:
        return False
    pid = doc.get("by_pid")
    return not (isinstance(pid, int) and pid > 0 and not _pid_alive(pid))


def take_meta_field(agent_id, key):
    """Read one meta.json field, write null in its place and return the old value, under a lock on
    meta.lock so that two waiters never both take the same pending prompt."""
    d = agent_dir(agent_id)
    path = os.path.join(d, "meta.json")
    try:
        lock = open(os.path.join(d, META_LOCK_FILE), "a")
    except OSError:
        return None
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(path, encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(meta, dict):
            return None
        value = meta.get(key)
        if value is not None:
            meta[key] = None
            meta["updated_at"] = time.time()
            core.atomic_write(path, json.dumps(meta, indent=2, ensure_ascii=False))
        return value


def norm_config(cfg):
    return os.path.realpath(os.path.expanduser(cfg)) if launches._non_default_config_dir(cfg) else ""


def pid_start(pid):
    """Start time of pid as ps prints it, or None when it cannot be read."""
    try:
        p = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    out = " ".join(p.stdout.split())
    return out if p.returncode == 0 and out else None


def tree_marker_path(root_session_id):
    name = re.sub(r"[^A-Za-z0-9._-]", "_", str(root_session_id)).lstrip(".") or "_"
    return os.path.join(str(core.state_dir()), TREE_SWITCH_DIR, f"{name}.json")


def write_tree_switching(root_session_id, target_config_dir, pid):
    core.atomic_write(tree_marker_path(root_session_id), json.dumps({
        "root_session_id": root_session_id,
        "target_config_dir": target_config_dir or "",
        "started_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "by_pid": pid,
        "by_pid_start": pid_start(pid),
    }, indent=2))


def clear_tree_switching(root_session_id):
    try:
        os.unlink(tree_marker_path(root_session_id))
    except FileNotFoundError:
        pass


def tree_switching(root_session_id):
    """The tree marker of root_session_id while it is valid (its process is alive with the recorded
    start time and the marker is younger than TREE_SWITCH_STALE_S), else None."""
    if not root_session_id:
        return None
    try:
        with open(tree_marker_path(root_session_id), encoding="utf-8") as f:
            doc = json.load(f)
        if not isinstance(doc, dict) or doc.get("root_session_id") != root_session_id:
            return None
        started = dt.datetime.fromisoformat(str(doc["started_at"]).replace("Z", "+00:00"))
        pid = doc["by_pid"]
        recorded_start = doc["by_pid_start"]
        if not isinstance(doc["target_config_dir"], str):
            return None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    if started.tzinfo is None:
        started = started.replace(tzinfo=dt.timezone.utc)
    if time.time() - started.timestamp() > TREE_SWITCH_STALE_S:
        return None
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or not _pid_alive(pid):
        return None
    if pid_start(pid) != recorded_start:
        return None
    return doc


def iter_metas():
    root = str(core.agent_root())
    if not os.path.isdir(root):
        return
    for name in sorted(os.listdir(root)):
        p = os.path.join(root, name, "meta.json")
        try:
            with open(p, encoding="utf-8") as f:
                yield name, json.load(f)
        except (OSError, ValueError):
            yield name, None


def read_result(meta):
    try:
        with open(os.path.join(agent_dir(meta["id"]), "result.json"), encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def read_done(meta):
    try:
        with open(os.path.join(agent_dir(meta["id"]), DONE_FILE), encoding="utf-8") as f:
            doc = json.load(f)
    except (FileNotFoundError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def fresh_done(meta, since_ns):
    doc = read_done(meta)
    if doc and isinstance(doc.get("at_ns"), int) and doc["at_ns"] > since_ns:
        return doc
    return None


def html_twin(result_file):
    """The up-to-date HTML page of a report as a string, or None. It never raises: a caller has
    already recorded the result or closed the tab, so an error here would lose that result."""
    if core.env_off("HERDR_AGENTS_HTML"):
        return None
    try:
        from .render.twins import fresh_twin
        twin = fresh_twin(result_file)
    except Exception as e:
        log(f"HTML page of {result_file} not checked: {e!r}")
        return None
    return str(twin) if twin else None


def done_summary(doc):
    summary = {"status": doc.get("status"), "result_file": doc.get("result_file"), "paths": doc.get("paths") or {}}
    html_file = html_twin(summary["result_file"])
    if html_file:
        summary["html_file"] = html_file
    return summary


def is_api_error_entry(e):
    """A transcript entry Claude Code synthesized for a failed API call (not model output).
    `<synthetic>` alone is not enough: Claude Code also writes non-error synthetic entries."""
    if e.get("isApiErrorMessage"):
        return True
    msg = e.get("message") or {}
    if msg.get("model") != "<synthetic>":
        return False
    content = msg.get("content")
    if isinstance(content, list):
        text = "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    else:
        text = content if isinstance(content, str) else ""
    return text.lstrip().startswith(API_ERROR_PREFIX)


def transcript_path_for(sid, config_dir=None):
    if not sid:
        return None
    base = os.path.expanduser(config_dir) if config_dir else os.path.join(str(core.home()), ".claude")
    paths = sorted(glob.glob(os.path.join(glob.escape(base), "projects", "*", f"{sid}.jsonl")))
    return paths[0] if paths else None


def meta_config_dir(meta):
    """The agent's CLAUDE_CONFIG_DIR: "" in meta means the default profile; only a meta without the
    key (written before it was recorded) falls back to the caller's environment."""
    value = meta.get("claude_config_dir")
    if value is None:
        return os.environ.get("CLAUDE_CONFIG_DIR") or ""
    return value


def meta_transcript_path(meta):
    r = read_result(meta) if meta.get("id") else None
    path = (r or {}).get("transcript_path")
    if path and (r or {}).get("session_id") in (None, meta.get("session_id")) and os.path.isfile(path):
        return path
    return transcript_path_for(meta.get("session_id"), meta.get("claude_config_dir"))


def assistant_entries(meta, since_ns):
    """The session transcript's assistant entries written after since_ns, newest first."""
    if not meta.get("session_id"):
        return
    path = meta_transcript_path(meta)
    if not path:
        return
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return
    for line in reversed(lines):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict) or e.get("type") != "assistant":
            continue
        ts = e.get("timestamp")
        try:
            if ts and dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1e9 < since_ns:
                return
        except ValueError:
            pass
        yield e


def ended_on_api_error(meta, since_ns):
    """True when the last assistant entry written after since_ns, tool calls included, is an API error."""
    last = next(assistant_entries(meta, since_ns), None)
    return last is not None and is_api_error_entry(last)


def transcript_last(meta, since_ns):
    """(text, api_error) of the last assistant text entry in the session transcript
    written after since_ns; api_error is None when there is no such entry."""
    for e in assistant_entries(meta, since_ns):
        content = (e.get("message") or {}).get("content")
        if isinstance(content, list):
            text = "\n".join(b.get("text", "") for b in content
                             if isinstance(b, dict) and b.get("type") == "text").strip()
            if text:
                return text, is_api_error_entry(e)
        elif isinstance(content, str) and content.strip():
            return content, is_api_error_entry(e)
    return "", None


def transcript_fallback(meta, since_ns):
    return transcript_last(meta, since_ns)[0]


def api_error_check(meta, since_ns, text):
    """True when the turn's final message is a Claude Code API error, not a result.

    The transcript's markers (isApiErrorMessage / model "<synthetic>") decide when the
    entry is found; without a transcript the "API Error:" prefix decides."""
    _, marked = transcript_last(meta, since_ns)
    if marked is not None:
        return marked
    return (text or "").lstrip().startswith(API_ERROR_PREFIX)


def api_error_hint(meta):
    sid = meta.get("session_id") or "?"
    cwd = meta.get("cwd")
    return (f"agent {meta['id']} (session {sid}) ended its turn on a Claude Code API error, so its work is "
            f"unfinished. The tab and files were kept. Resume with "
            f"`{cli_ref()} send {meta['id']} --prompt continue --wait --close`, or if the tab is gone, "
            f"`cd {shlex.quote(cwd) if cwd else '<cwd>'} && "
            f"{claude_invocation(meta.get('claude_config_dir'))} --resume {sid}`")


def emit(meta, status, result_text=None, as_json=False, extra=None):
    """Report an outcome: result text on stdout, status on stderr (or one JSON doc)."""
    d = agent_dir(meta["id"])
    done = (extra or {}).get("done") if status == "done" else None
    if done is not None and as_json:
        doc = {"id": meta["id"], "tab_id": meta.get("tab_id"), "pane_id": meta.get("pane_id"), "dir": d,
               "session_id": meta.get("session_id"), **done_summary(done)}
        doc.update({k: v for k, v in (extra or {}).items() if k != "done"})
        print(json.dumps(doc, ensure_ascii=False, indent=2))
        return
    if done is not None:
        print(json.dumps(done_summary(done), ensure_ascii=False), flush=True)
        for k, v in (extra or {}).items():
            if k != "done" and v not in (None, ""):
                log(f"{k}: {v}")
        log(f"id={meta['id']} status=done done_status={done.get('status')} tab={meta.get('tab_id')} "
            f"session={meta.get('session_id')}")
        return
    if as_json:
        doc = {
            "id": meta["id"], "status": status, "tab_id": meta.get("tab_id"),
            "pane_id": meta.get("pane_id"), "dir": d,
            "result_path": os.path.join(d, "result.md"), "result": result_text,
            "session_id": meta.get("session_id"),
        }
        doc.update(extra or {})
        print(json.dumps(doc, ensure_ascii=False, indent=2))
        return
    if result_text is not None:
        sys.stdout.write(result_text if result_text.endswith("\n") else result_text + "\n")
        sys.stdout.flush()
    for k, v in (extra or {}).items():
        if k == "screen" and v:
            log("terminal snapshot:\n" + v)
        elif v not in (None, ""):
            log(f"{k}: {v}")
    log(f"id={meta['id']} status={status} tab={meta.get('tab_id')} session={meta.get('session_id')}")
