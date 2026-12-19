"""herdr-agent switch-profile: relaunch the live sub-agents of a root session on another Claude
profile (CLAUDE_CONFIG_DIR) with --resume <same session id>, deepest first."""
import argparse
import json
import os
import signal
import subprocess
import time

from . import core, launches, restore, sessions
from .core import EXIT_ERR, EXIT_OK, EXIT_USAGE
from .herdr import HerdrError, agent_info, process_info
from .results import (SWITCH_PROMPTS, api_error_check, clear_switching, fresh_done, iter_metas, read_result,
                      update_meta, write_switching)
from .spawn import send_prompt
from .trust import is_trusted

EXIT_REFUSED = 3
READY_STATES = ("idle", "done")
CONFIG_ENV = "CLAUDE_CONFIG_DIR"
ACCOUNT_DIALOG_ENV = "CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG"
TIMEOUTS = {
    "working": ("HERDR_AGENT_SWITCH_WORKING_S", 30.0),
    "blocked": ("HERDR_AGENT_SWITCH_BLOCKED_S", 60.0),
    "term": ("HERDR_AGENT_SWITCH_TERM_S", 15.0),
    "ready": ("HERDR_AGENT_SWITCH_READY_S", 60.0),
    "poll": ("HERDR_AGENT_SWITCH_POLL_S", 0.5),
}


def timeout(name):
    env, default = TIMEOUTS[name]
    return max(0.0, core.env_float(env, default))


def log(msg):
    core.log(f"switch-profile: {msg}")


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="herdr-agent switch-profile", allow_abbrev=False,
                                 description="Relaunch the live sub-agents of a root session on another "
                                             "Claude profile, deepest first, with the same session ids.")
    ap.add_argument("--root", required=True, help="root session id whose agent tree is switched")
    ap.add_argument("--config-dir", required=True,
                    help="target CLAUDE_CONFIG_DIR; \"\" for the default profile (variable unset)")
    ap.add_argument("--target-name", help="profile name used in the prompt sent to relaunched agents")
    ap.add_argument("--check", action="store_true", help="only validate; list what would be switched")
    ap.add_argument("--json", action="store_true", help="print one JSON document")
    return ap.parse_args(argv)


def norm_config(cfg):
    return os.path.realpath(os.path.expanduser(cfg)) if launches._non_default_config_dir(cfg) else ""


def tree_depth(meta, metas):
    depth, seen, cur = 0, set(), meta
    while cur and cur.get("parent_agent_id") and cur["id"] not in seen:
        seen.add(cur["id"])
        depth += 1
        cur = metas.get(cur["parent_agent_id"])
    return max(depth, int(meta.get("depth") or 0))


def tree_agents(root):
    metas = {name: m for name, m in iter_metas() if m}
    mine = [m for m in metas.values() if m.get("root_session_id") == root and not m.get("closed")]
    if not mine:
        return []
    current = sessions.current_socket()
    mine = [m for m in mine if sessions.in_current(m, current)]
    return sorted(mine, key=lambda m: (-tree_depth(m, metas), m.get("created_at") or 0, m["id"]))


def classify(agents, target):
    """Split agents into (to switch [(meta, launch record)], skipped, failed)."""
    todo, skipped, failed = [], [], []
    for m in agents:
        aid = m["id"]
        try:
            info = agent_info(aid)
        except HerdrError as e:
            failed.append({"id": aid, "error": f"herdr: {e}"})
            continue
        if info is None:
            skipped.append({"id": aid, "reason": "not running"})
            continue
        if norm_config(m.get("claude_config_dir")) == norm_config(target):
            skipped.append({"id": aid, "reason": "already on the target profile"})
            continue
        rec = launches.get(m.get("session_id") or "") if m.get("session_id") else None
        if rec is None:
            skipped.append({"id": aid, "reason": "no launch record; it cannot be relaunched"})
            continue
        todo.append((m, rec))
    return todo, skipped, failed


def untrusted_dirs(todo, target):
    out = []
    for m, rec in todo:
        cwd = rec.get("cwd") or m.get("cwd")
        if cwd and cwd not in out and not is_trusted(cwd, config_dir=target):
            out.append(cwd)
    return out


def agent_state(aid):
    info = agent_info(aid)
    return None if info is None else (info.get("agent_status") or "unknown")


def settle_state(aid):
    """The state to relaunch from: a working turn gets up to 30 s to end and a dialog up to
    60 s to be answered; returns working, blocked, idle, or None once the agent is gone."""
    poll = timeout("poll") or 0.1
    state = agent_state(aid)
    for phase in ("working", "blocked"):
        end = time.monotonic() + timeout(phase)
        while state == phase and time.monotonic() < end:
            time.sleep(poll)
            state = agent_state(aid)
    if state is None:
        return None
    return state if state in ("working", "blocked") else "idle"


def fresh_result(meta):
    r = read_result(meta)
    return r if r and r.get("written_at_ns", 0) > (meta.get("last_prompt_at_ns") or 0) else None


def lost_background(meta):
    r = fresh_result(meta)
    return bool(r and (r.get("background_tasks") or r.get("pending_messages")))


def finished(meta, state):
    if meta.get("interactive"):
        return fresh_done(meta, meta.get("last_prompt_at_ns") or 0) is not None
    if state != "idle":
        return False
    return bool(fresh_result(meta)) and not lost_background(meta)


def prompt_key(meta, state):
    if state == "idle" and not meta.get("interactive"):
        if lost_background(meta) or api_error_check(meta, meta.get("last_prompt_at_ns") or 0, ""):
            return "working"
    return state


def ps_row(pid):
    """(state, command) of pid from ps, or None when no such process exists."""
    try:
        p = subprocess.run(["ps", "-o", "stat=", "-o", "command=", "-p", str(pid)],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    line = p.stdout.strip()
    if p.returncode != 0 or not line:
        return None
    parts = line.split(None, 1)
    return parts[0], (parts[1] if len(parts) > 1 else "")


def running(pid):
    row = ps_row(pid)
    return bool(row) and not row[0].startswith("Z")


def is_claude_command(command):
    return any(os.path.basename(tok) == "claude" for tok in command.split()[:2])


def claude_pids(pane_id):
    info = process_info(pane_id)
    pids = []
    for proc in info.get("foreground_processes") or []:
        pid = proc.get("pid")
        if not isinstance(pid, int) or pid <= 1 or pid == os.getpid() or not restore._is_claude(proc):
            continue
        row = ps_row(pid)
        if row and not row[0].startswith("Z") and is_claude_command(row[1]):
            pids.append(pid)
    return pids


def terminate(pid):
    """SIGTERM, wait, SIGTERM again, wait. Never SIGKILL: a killed claude may lose the tail of
    its transcript, which the relaunch resumes from."""
    poll = timeout("poll") or 0.1
    for _ in range(2):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        end = time.monotonic() + timeout("term")
        while time.monotonic() < end:
            if not running(pid):
                return True
            time.sleep(poll)
        if not running(pid):
            return True
    return False


def stop_old(meta):
    aid = meta["id"]
    try:
        info = agent_info(aid)
        gone = info is None
    except HerdrError:
        info, gone = None, False
    pane_id = (info or {}).get("pane_id") or meta.get("pane_id")
    if not pane_id:
        if gone:
            return None
        return "pane id of the live agent is unknown; cannot confirm the old claude exited, not relaunched"
    try:
        pids = claude_pids(pane_id)
    except HerdrError as e:
        if gone:
            return None
        return f"herdr pane process-info failed ({e}); cannot confirm the old claude exited, not relaunched"
    for pid in pids:
        log(f"{aid}: SIGTERM claude pid {pid}")
        if not terminate(pid):
            return f"claude (pid {pid}) did not exit after two SIGTERMs; left running on the old profile"
    return None


def retarget(rec, meta, target):
    env = {str(k): str(v) for k, v in (rec.get("env") or {}).items()}
    if target:
        env[CONFIG_ENV] = target
    else:
        env.pop(CONFIG_ENV, None)
    env[ACCOUNT_DIALOG_ENV] = "1"
    fields = {"claude_config_dir": target, "env": env}
    match_env = rec.get("match_env")
    if isinstance(match_env, dict) and CONFIG_ENV in match_env:
        match_env = dict(match_env)
        if target:
            match_env[CONFIG_ENV] = target
        else:
            match_env.pop(CONFIG_ENV, None)
        fields["match_env"] = match_env
    updated = launches.update(rec["session_id"], **fields) or dict(rec, **fields)
    update_meta(meta["id"], base=meta, claude_config_dir=target)
    return updated


def old_pane(rec, meta):
    snap = restore.snapshot()
    pane, _how = restore.match(rec, snap, set())
    if pane is None:
        pane = {"pane_id": meta.get("pane_id"), "tab_id": meta.get("tab_id"),
                "workspace_id": meta.get("workspace_id") or rec.get("workspace_id"),
                "cwd": rec.get("cwd") or meta.get("cwd")}
    return pane, snap


def wait_ready(aid):
    poll = timeout("poll") or 0.1
    end = time.monotonic() + timeout("ready")
    while True:
        state = agent_state(aid)
        if state in READY_STATES or state == "blocked" or time.monotonic() >= end:
            return state
        time.sleep(poll)


def read_meta(aid, fallback):
    try:
        return core.read_json(os.path.join(str(core.agent_root()), aid, "meta.json"))
    except (OSError, ValueError):
        return dict(fallback)


def switch_agent(m, rec, target, label):
    """Relaunch one agent (D19). Returns ("switched", entry) or ("skipped"|"failed", entry)."""
    aid = m["id"]
    state = settle_state(aid)
    meta = read_meta(aid, m)
    if meta.get("closed"):
        return "skipped", {"id": aid, "reason": "closed during the switch"}
    if state is None:
        return "skipped", {"id": aid, "reason": "exited during the switch"}
    done = finished(meta, state)
    key = prompt_key(meta, state)
    write_switching(aid, target)
    error = stop_old(meta)
    if error:
        return "failed", {"id": aid, "error": error}
    rec = retarget(launches.get(rec["session_id"]) or rec, meta, target)
    pane, snap = old_pane(rec, meta)
    status = restore.relaunch(rec, pane, snap, lambda msg: log(f"{aid}: {msg.strip()}"))
    entry = {"id": aid, "session_id": rec["session_id"], "state": "finished" if done else state}
    if status != "running":
        return "failed", {"id": aid, "error": f"relaunch on the target profile ended {status}: "
                                              f"{read_meta(aid, m).get('error') or 'see the tab'}"}
    if done:
        return "switched", entry
    ready = wait_ready(aid)
    if ready not in READY_STATES:
        entry["prompt"] = f"not sent (agent is {ready or 'gone'})"
        return "switched", entry
    _meta, sent, extra = send_prompt(read_meta(aid, m), SWITCH_PROMPTS[key].format(target=label))
    why = extra.get("error") or extra.get("hint") or ""
    entry["prompt"] = "sent" if sent == "working" else f"not sent ({sent}: {why})"
    return "switched", entry


def report(doc, as_json, check):
    if as_json:
        print(json.dumps(doc, indent=2, ensure_ascii=False))
        return
    verb = "would switch" if check else "switched"
    for e in doc["switched"]:
        print(f"{verb} {e['id']} ({e['session_id']})")
    for e in doc["skipped"]:
        print(f"skipped {e['id']}: {e['reason']}")
    for e in doc["failed"]:
        print(f"failed {e['id']}: {e['error']}")
    for d in doc["untrusted"]:
        print(f"untrusted in the target profile: {d}")
    if doc.get("error"):
        print(f"refused: {doc['error']}")
    if not any(doc[k] for k in ("switched", "skipped", "failed", "untrusted")) and not doc.get("error"):
        print("no live sub-agents to switch")


def run(args):
    target = os.path.abspath(os.path.expanduser(args.config_dir)) if args.config_dir else ""
    label = args.target_name or target or "default"
    doc = {"switched": [], "skipped": [], "failed": [], "untrusted": []}
    lock = restore._acquire_lock()
    if lock is None:
        doc["error"] = "another switch-profile or a Herdr restore is running; retry when it ends"
        report(doc, args.json, args.check)
        return EXIT_REFUSED
    try:
        todo, doc["skipped"], doc["failed"] = classify(tree_agents(args.root), target)
        doc["untrusted"] = untrusted_dirs(todo, target)
        if doc["untrusted"]:
            doc["error"] = (f"the target profile does not trust {', '.join(doc['untrusted'])}; run claude there "
                            f"once with that profile and accept the trust dialog")
            report(doc, args.json, args.check)
            return EXIT_REFUSED
        if args.check:
            doc["switched"] = [{"id": m["id"], "session_id": m["session_id"]} for m, _rec in todo]
            report(doc, args.json, args.check)
            return EXIT_ERR if doc["failed"] else EXIT_OK
        for m, _rec in todo:
            write_switching(m["id"], target)
        try:
            for m, rec in todo:
                try:
                    outcome, entry = switch_agent(m, rec, target, label)
                except Exception as e:
                    outcome, entry = "failed", {"id": m["id"], "error": str(e) or repr(e)}
                finally:
                    clear_switching(m["id"])
                doc[outcome].append(entry)
                log(f"{m['id']}: {outcome}")
        finally:
            for m, _rec in todo:
                clear_switching(m["id"])
        report(doc, args.json, args.check)
        return EXIT_ERR if doc["failed"] else EXIT_OK
    finally:
        lock.close()


def main(argv):
    args = parse_args(argv[1:])
    if not args.root.strip():
        log("--root must not be empty")
        return EXIT_USAGE
    return run(args)
