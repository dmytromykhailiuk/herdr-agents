"""herdr-agent switch-profile: relaunch the live sub-agents of a root session on another Claude
profile (CLAUDE_CONFIG_DIR) with --resume <same session id>, deepest first."""
import argparse
import json
import os
import signal
import subprocess
import time

from . import core, launches, restore, sessions
from .core import EXIT_ERR, EXIT_OK, EXIT_SWITCH_REFUSED, EXIT_USAGE
from .herdr import HerdrError, agent_info, process_info
from .results import (SWITCH_PROMPTS, clear_switching, clear_tree_switching, ended_on_api_error, fresh_done, iter_metas,
                      norm_config, read_result, update_meta, write_switching, write_tree_switching)
from .spawn import send_prompt
from .trust import grant_in_profile, inheritable_parent, is_trusted
from .waiting import turn_since

EXIT_REFUSED = EXIT_SWITCH_REFUSED
EXIT_SIGTERM = 143
READY_STATES = ("idle", "done")
SETTLE_PHASES = ("working", "blocked", "unknown")
NOT_LIVE_REASONS = ("not running", "exited during the switch", "closed during the switch", "finished")
FALLBACK = "previous profile"
PENDING_BLOCKED = "pending (blocked on a dialog)"
INTERRUPTED = "switch-profile was interrupted during the relaunch"
CONFIG_ENV = "CLAUDE_CONFIG_DIR"
ACCOUNT_DIALOG_ENV = "CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG"
TIMEOUTS = {
    "working": ("HERDR_AGENT_SWITCH_WORKING_S", 30.0),
    "blocked": ("HERDR_AGENT_SWITCH_BLOCKED_S", 60.0),
    "unknown": ("HERDR_AGENT_SWITCH_UNKNOWN_S", 30.0),
    "term": ("HERDR_AGENT_SWITCH_TERM_S", 15.0),
    "ready": ("HERDR_AGENT_SWITCH_READY_S", 60.0),
    "poll": ("HERDR_AGENT_SWITCH_POLL_S", 0.5),
}
OVERRIDES = {}
INFLIGHT = {}


def timeout(name):
    if name in OVERRIDES:
        return OVERRIDES[name]
    env, default = TIMEOUTS[name]
    return max(0.0, core.env_float(env, default))


def log(msg):
    core.log(f"switch-profile: {msg}")


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="herdr-agent switch-profile", allow_abbrev=False,
                                 description="Relaunch the live sub-agents of a root session on another "
                                             "Claude profile, deepest first, with the same session ids.")
    ap.add_argument("--root", required=True, help="root session id whose agent tree is switched")
    ap.add_argument("--config-dir",
                    help="target CLAUDE_CONFIG_DIR; \"\" for the default profile (variable unset); "
                         "required unless --release")
    ap.add_argument("--target-name", help="profile name used in the prompt sent to relaunched agents")
    ap.add_argument("--check", action="store_true", help="only validate; list what would be switched")
    ap.add_argument("--json", action="store_true", help="print one JSON document")
    ap.add_argument("--hold-pid", type=int, metavar="PID",
                    help="keep the tree marker after the run, valid while PID lives (released with --release)")
    ap.add_argument("--release", action="store_true", help="only remove the tree marker of --root")
    ap.add_argument("--working-timeout", type=float, metavar="S",
                    help="seconds a working turn gets to end (overrides HERDR_AGENT_SWITCH_WORKING_S)")
    args = ap.parse_args(argv)
    if not args.release and args.config_dir is None:
        ap.error("--config-dir is required unless --release is given")
    if args.hold_pid is not None and args.hold_pid <= 0:
        ap.error("--hold-pid must be a positive pid")
    return args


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
        if already_finished(m):
            skipped.append({"id": aid, "reason": "finished"})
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


def agent_dirs(todo):
    return list(dict.fromkeys(filter(None, (rec.get("cwd") or m.get("cwd") for m, rec in todo))))


def untrusted_dirs(todo, target):
    return [cwd for cwd in agent_dirs(todo)
            if not is_trusted(cwd, config_dir=target) and not inheritable_parent(cwd, target)]


def trust_dirs(todo, target):
    return [cwd for cwd in agent_dirs(todo)
            if not is_trusted(cwd, config_dir=target) and not grant_in_profile(cwd, target)]


def agent_state(aid):
    info = agent_info(aid)
    return None if info is None else (info.get("agent_status") or "unknown")


def settle_state(aid):
    """The state to relaunch from: a working turn, a dialog and herdr's `unknown` each get their own
    limit to end; returns working, blocked, idle, or None once the agent is gone."""
    poll = timeout("poll") or 0.1
    state = agent_state(aid)
    ends = {}
    while state in SETTLE_PHASES:
        end = ends.setdefault(state, time.monotonic() + timeout(state))
        if time.monotonic() >= end:
            break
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


def already_finished(meta):
    """An agent whose work is over: an interactive one with a done.json newer than its last prompt, or
    one whose parent already took its result (status done; a later prompt sets it back to working)."""
    if meta.get("interactive") and fresh_done(meta, meta.get("last_prompt_at_ns") or 0) is not None:
        return True
    return meta.get("status") == "done"


def finished(meta, state):
    if meta.get("interactive"):
        return fresh_done(meta, meta.get("last_prompt_at_ns") or 0) is not None
    if state != "idle":
        return False
    return bool(fresh_result(meta)) and not lost_background(meta)


def kept_result_ns(meta):
    if meta.get("interactive"):
        return None
    r = fresh_result(meta)
    return r.get("written_at_ns") if r else None


def prompt_key(meta, state):
    if not meta.get("interactive"):
        return "working"
    if state == "idle" and ended_on_api_error(meta, turn_since(meta)):
        return "api_error"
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


def begin_relaunch(meta, target):
    INFLIGHT.clear()
    INFLIGHT.update(id=meta["id"], base=meta, target=target)


def end_relaunch():
    INFLIGHT.clear()


def mark_interrupted():
    """SIGTERM came after the old claude was told to exit and before a relaunch ended, so the agent
    may be gone with no new one coming: say so in meta, as a failed fallback does."""
    cur = dict(INFLIGHT)
    end_relaunch()
    if not cur:
        return
    log(f"{cur['id']}: {INTERRUPTED}; marking it switch_failed")
    try:
        update_meta(cur["id"], base=cur["base"], switch_failed={"error": INTERRUPTED, "at_ns": time.time_ns(),
                                                                "target_config_dir": cur["target"]})
    except Exception as e:
        log(f"{cur['id']}: could not write switch_failed: {e}")


def stop_old(meta, target):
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
    begin_relaunch(meta, target)
    for pid in pids:
        log(f"{aid}: SIGTERM claude pid {pid}")
        if not terminate(pid):
            end_relaunch()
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


def mark_relaunched(aid, base, kept_ns=None):
    update_meta(aid, base=base, relaunched_at_ns=time.time_ns(), relaunch_kept_result_ns=kept_ns,
                pending_switch_prompt=None, switch_failed=None)


def mark_pending(aid, base, text):
    update_meta(aid, base=base, pending_switch_prompt={"text": text, "at_ns": time.time_ns()})


def after_relaunch(aid, status, text, target, base, entry, kept_ns=None):
    """Record the relaunch and deliver the prompt, or leave it in meta for `wait` to send later.
    kept_ns names the result that already answers the current prompt, so `wait` still returns it."""
    mark_relaunched(aid, base, kept_ns)
    if text is None:
        return
    if status == "blocked":
        mark_pending(aid, base, text)
        entry["prompt"] = PENDING_BLOCKED
        return
    write_switching(aid, target)
    ready = wait_ready(aid)
    if ready not in READY_STATES:
        mark_pending(aid, base, text)
        entry["prompt"] = f"not sent (agent is {ready or 'gone'})"
        return
    _meta, sent, extra = send_prompt(read_meta(aid, base), text)
    if sent == "working":
        entry["prompt"] = "sent"
        return
    mark_pending(aid, base, text)
    why = extra.get("error") or extra.get("hint") or ""
    entry["prompt"] = f"not sent ({sent}: {why})"


def restore_snapshot(before, meta_cfg, aid, base):
    """Put back the launch record and meta profile taken before retarget (retarget itself would also
    keep CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1, which the previous profile never had)."""
    fields = {"env": dict(before.get("env") or {}), "claude_config_dir": before.get("claude_config_dir")}
    if isinstance(before.get("match_env"), dict):
        fields["match_env"] = dict(before["match_env"])
    restored = launches.update(before["session_id"], **fields) or dict(before, **fields)
    update_meta(aid, base=base, claude_config_dir=meta_cfg)
    return restored


def close_failed_tab(tab, logf):
    if tab.get("pane_id"):
        restore._close_pane({"pane_id": tab["pane_id"], "tab_id": tab.get("tab_id")}, {"panes": {}}, logf)


def fresh_snapshot():
    try:
        return restore.snapshot()
    except HerdrError:
        return {"panes": {}, "by_sid": {}, "by_name": {}}


def switch_agent(m, rec, target, label):
    """Relaunch one agent. Returns ("switched"|"skipped"|"failed", entry)."""
    aid = m["id"]
    state = settle_state(aid)
    meta = read_meta(aid, m)
    if meta.get("closed"):
        return "skipped", {"id": aid, "reason": "closed during the switch"}
    if state is None:
        return "skipped", {"id": aid, "reason": "exited during the switch"}
    if already_finished(meta):
        return "skipped", {"id": aid, "reason": "finished"}
    done = finished(meta, state)
    kept_ns = kept_result_ns(meta) if done else None
    key = prompt_key(meta, state)
    write_switching(aid, target)
    error = stop_old(meta, target)
    if error:
        return "failed", {"id": aid, "error": error}
    sid = rec["session_id"]
    before = dict(launches.get(sid) or rec)
    meta_cfg = meta.get("claude_config_dir")

    def logf(msg):
        log(f"{aid}: {msg.strip()}")

    rec = retarget(before, meta, target)
    pane, snap = old_pane(rec, meta)
    tried = {}
    status = restore.relaunch(rec, pane, snap, logf, out=tried)
    entry = {"id": aid, "session_id": sid, "state": "finished" if done else state}
    if status in ("running", "blocked"):
        end_relaunch()
        text = None if done else SWITCH_PROMPTS[key].format(target=label)
        after_relaunch(aid, status, text, target, meta, entry, kept_ns)
        return "switched", entry
    target_error = (f"relaunch on the target profile ended {status}: "
                    f"{read_meta(aid, m).get('error') or 'see the tab'}")
    if tried.get("tab_id"):
        close_failed_tab(tried, logf)
        fb_pane, close_old = tried, False
    else:
        fb_pane, close_old = pane, True
    old_rec = restore_snapshot(before, meta_cfg, aid, meta)
    write_switching(aid, target)
    log(f"{aid}: {target_error}; relaunching on the previous profile")
    fb_status = restore.relaunch(old_rec, fb_pane, fresh_snapshot(), logf, close_old=close_old)
    if fb_status not in ("running", "blocked"):
        err = (f"{target_error}; relaunch on the previous profile ended {fb_status}: "
               f"{read_meta(aid, m).get('error') or 'see the tab'}")
        update_meta(aid, base=meta, switch_failed={"error": err, "at_ns": time.time_ns(),
                                                   "target_config_dir": target})
        end_relaunch()
        return "failed", {"id": aid, "error": err, "dead": True}
    end_relaunch()
    failed = {"id": aid, "error": target_error, "fallback": FALLBACK, "state": entry["state"]}
    text = None if done else SWITCH_PROMPTS[key].format(target=meta_cfg or "default")
    after_relaunch(aid, fb_status, text, target, meta, failed, kept_ns)
    return "failed", failed


def live_ids(doc):
    out = [e["id"] for e in doc["switched"]]
    out += [e["id"] for e in doc["failed"] if not e.get("dead")]
    out += [e["id"] for e in doc["skipped"] if e.get("reason") not in NOT_LIVE_REASONS]
    return out


def report(doc, as_json, check):
    doc["live"] = live_ids(doc)
    if as_json:
        print(json.dumps(doc, indent=2, ensure_ascii=False))
        return
    verb = "would switch" if check else "switched"
    for e in doc["switched"]:
        print(f"{verb} {e['id']} ({e['session_id']})" + (f"; prompt {e['prompt']}" if e.get("prompt") else ""))
    for e in doc["skipped"]:
        print(f"skipped {e['id']}: {e['reason']}")
    for e in doc["failed"]:
        if e.get("dead"):
            tail = "; dead: not running on either profile"
        elif e.get("fallback"):
            tail = f"; fallback: running on the {e['fallback']}"
        else:
            tail = ""
        print(f"failed {e['id']}: {e['error']}{tail}")
    for d in doc["untrusted"]:
        print(f"untrusted in the target profile: {d}")
    if doc["live"]:
        print(f"live: {', '.join(doc['live'])}")
    if doc.get("error"):
        print(f"refused: {doc['error']}")
    if not any(doc[k] for k in ("switched", "skipped", "failed", "untrusted")) and not doc.get("error"):
        print("no live sub-agents to switch")


def refuse_untrusted(doc, args):
    doc["error"] = (f"the target profile does not trust {', '.join(doc['untrusted'])}; run claude there "
                    f"once with that profile and accept the trust dialog")
    report(doc, args.json, args.check)
    return EXIT_REFUSED


def run(args):
    target = os.path.abspath(os.path.expanduser(args.config_dir)) if args.config_dir else ""
    label = args.target_name or target or "default"
    doc = {"switched": [], "skipped": [], "failed": [], "untrusted": [], "live": []}
    lock = restore._acquire_lock()
    if lock is None:
        doc["error"] = "another switch-profile or a Herdr restore is running; retry when it ends"
        report(doc, args.json, args.check)
        return EXIT_REFUSED
    try:
        todo, doc["skipped"], doc["failed"] = classify(tree_agents(args.root), target)
        doc["untrusted"] = untrusted_dirs(todo, target)
        if doc["untrusted"]:
            return refuse_untrusted(doc, args)
        if args.check:
            doc["switched"] = [{"id": m["id"], "session_id": m["session_id"]} for m, _rec in todo]
            report(doc, args.json, args.check)
            return EXIT_ERR if doc["failed"] else EXIT_OK
        doc["untrusted"] = trust_dirs(todo, target)
        if doc["untrusted"]:
            return refuse_untrusted(doc, args)
        write_tree_switching(args.root, target, args.hold_pid or os.getpid())
        try:
            switch_todo(todo, target, label, doc)
        finally:
            if not args.hold_pid:
                clear_tree_switching(args.root)
        report(doc, args.json, args.check)
        return EXIT_ERR if doc["failed"] else EXIT_OK
    finally:
        lock.close()


def switch_todo(todo, target, label, doc):
    for m, _rec in todo:
        write_switching(m["id"], target)
    try:
        for m, rec in todo:
            try:
                outcome, entry = switch_agent(m, rec, target, label)
            except Exception as e:
                outcome, entry = "failed", {"id": m["id"], "error": str(e) or repr(e)}
            except SystemExit as e:
                if e.code == EXIT_SIGTERM:
                    mark_interrupted()
                raise
            finally:
                end_relaunch()
                clear_switching(m["id"])
            doc[outcome].append(entry)
            log(f"{m['id']}: {outcome}")
    finally:
        for m, _rec in todo:
            clear_switching(m["id"])


def release(args):
    clear_tree_switching(args.root)
    if args.json:
        print(json.dumps({"released": args.root}))
    return EXIT_OK


def on_sigterm(_signum, _frame):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    log("SIGTERM; removing the switch markers and exiting")
    raise SystemExit(EXIT_SIGTERM)


def main(argv):
    args = parse_args(argv[1:])
    if not args.root.strip():
        log("--root must not be empty")
        return EXIT_USAGE
    if args.release:
        return release(args)
    if args.working_timeout is not None:
        OVERRIDES["working"] = max(0.0, args.working_timeout)
    signal.signal(signal.SIGTERM, on_sigterm)
    return run(args)
