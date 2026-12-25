import json
import os
import re
import shutil
import sys
import time

from . import INTEGRATION, __version__, artifacts, core, policy, sessions
from .core import EXIT_BLOCKED, EXIT_ERR, EXIT_NORESULT, EXIT_OK, EXIT_USAGE, die, log
from .herdr import HerdrError, agent_info, herdr, on_socket, pane_exists, screen
from .results import (DONE_FILE, STATUS_EXIT, agent_dir, cli_ref, emit, html_twin, iter_metas, load_meta,
                      read_done, read_result, switching, update_meta)
from .spawn import do_spawn, launches_call, read_prompt, require_herdr, send_prompt
from .waiting import close_agent, close_orphans, close_tree, finish, wait_any

PATH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
RECORD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
DONE_SCHEMA = 1
DONE_INDEX = "done"


def cmd_spawn(args):
    meta, status, extra = do_spawn(args, read_prompt(args))
    if status == "working" and not args.json:
        print(meta["id"], flush=True)
    emit(meta, status, None, args.json, extra)
    return EXIT_OK if status == "working" else STATUS_EXIT.get(status, EXIT_ERR)


def cmd_run(args):
    meta, status, extra = do_spawn(args, read_prompt(args))
    if status != "working":
        emit(meta, status, None, args.json, extra)
        return STATUS_EXIT.get(status, EXIT_ERR)
    log(f"spawned {meta['id']} in tab {meta['tab_id']}; waiting")
    status, text, extra = wait_any(meta, args.timeout)
    return finish(meta, status, text, extra, args, close_on_done=not args.keep)


def cmd_wait(args):
    require_herdr()
    meta = load_meta(args.id)
    status, text, extra = wait_any(meta, args.timeout)
    return finish(meta, status, text, extra, args, close_on_done=args.close)


def cmd_send(args):
    require_herdr()
    meta = load_meta(args.id)
    meta, status, extra = send_prompt(meta, read_prompt(args))
    if status != "working" or not args.wait:
        emit(meta, status, None, args.json, extra)
        return EXIT_OK if status == "working" else STATUS_EXIT.get(status, EXIT_ERR)
    status, text, extra = wait_any(meta, args.timeout)
    return finish(meta, status, text, extra, args, close_on_done=args.close)


def cmd_keys(args):
    """Answer a dialog, then wait until herdr no longer reports it as blocked."""
    require_herdr()
    meta = load_meta(args.id)
    herdr("agent", "send-keys", meta["id"], *args.keys, timeout=15)
    deadline = time.monotonic() + 10
    state = None
    while time.monotonic() < deadline:
        time.sleep(0.5)
        info = agent_info(meta["id"])
        state = (info or {}).get("agent_status")
        if state != "blocked":
            break
    if state is None and switching(meta["id"]):
        log(f"{meta['id']}: sent {' '.join(args.keys)}; the agent is being relaunched on another Claude profile")
        return EXIT_OK
    update_meta(meta["id"], base=meta, status="working" if state == "working" else (state or "dead"))
    log(f"{meta['id']}: sent {' '.join(args.keys)}; now {state or 'gone'}")
    if state == "blocked":
        log(f"still blocked (another dialog?); inspect with `{cli_ref()} screen {meta['id']}`")
        return EXIT_BLOCKED
    return EXIT_OK


def cmd_result(args):
    meta = load_meta(args.id)
    path = os.path.join(agent_dir(meta["id"]), "result.md")
    if not os.path.exists(path):
        die(f"no result yet for {args.id}", EXIT_NORESULT)
    with open(path, encoding="utf-8") as f:
        sys.stdout.write(f.read())
    return EXIT_OK


def cmd_screen(args):
    require_herdr()
    meta = load_meta(args.id)
    print(screen(meta, args.lines))
    return EXIT_OK


def live_status(meta):
    try:
        info = agent_info(meta["id"])
        if info:
            return info.get("agent_status", "unknown")
        return "pane-only" if pane_exists(meta.get("pane_id")) else "gone"
    except HerdrError:
        return "unknown"


def cmd_status(args):
    require_herdr()
    meta = load_meta(args.id)
    meta["live"] = live_status(meta)
    r = read_result(meta)
    meta["has_result"] = bool(r and r.get("written_at_ns", 0) > meta.get("last_prompt_at_ns", 0))
    if meta.get("interactive"):
        meta["done"] = read_done(meta)
    print(json.dumps(meta, indent=2, ensure_ascii=False))
    return EXIT_OK


def live_in_session(meta, sock):
    try:
        with on_socket(sock):
            info = agent_info(meta["id"])
            if info:
                return info.get("agent_status", "unknown")
            return "pane-only" if pane_exists(meta.get("pane_id")) else "gone"
    except HerdrError as e:
        return "stopped" if e.code == sessions.SERVER_NOT_RUNNING else "unknown"


def cmd_list(args):
    require_herdr()
    current = sessions.current_socket()
    show_all = getattr(args, "all", False)
    rows = []
    for name, meta in iter_metas():
        if meta is None:
            row = {"id": name, "status": "corrupt", "live": "?", "cwd": None, "root_session_id": None}
            if show_all:
                row["session"] = "?"
            rows.append(row)
            continue
        sock = sessions.meta_socket(meta)
        if sessions.in_current(meta, current):
            live = live_status(meta)
            if sock is None and current and live == "gone" and not show_all:
                continue
        elif show_all:
            live = live_in_session(meta, sock)
        else:
            continue
        row = {"id": name, "status": meta.get("status"), "live": live, "tab": meta.get("tab_id"),
               "age_min": round((time.time() - meta.get("created_at", time.time())) / 60, 1),
               "cwd": os.path.realpath(meta["cwd"]) if meta.get("cwd") else None,
               "root_session_id": meta.get("root_session_id") or None}
        if show_all:
            row["session"] = sock or "?"
        rows.append(row)
    if args.json:
        print(json.dumps(rows, indent=2))
    elif not rows:
        print("no herdr agents")
    else:
        for r in rows:
            line = f"{r['id']:<34} {str(r['status']):<10} live={r['live']:<9} tab={r.get('tab')} age={r.get('age_min')}m"
            print(line + (f" session={r['session']}" if show_all else ""))
    return EXIT_OK


def cmd_close(args):
    require_herdr()
    meta = load_meta(args.id)
    if not args.force and live_status(meta) == "working":
        die(f"{args.id} is still working; pass --force to close anyway")
    children = close_tree(meta["id"], force=True)
    if children:
        log(f"{args.id}: closed descendants {', '.join(children)}")
    closed = close_agent(meta, keep_files=args.keep_files)
    log(f"{args.id}: closed {closed or 'nothing (already gone)'}; files {'kept' if args.keep_files else 'removed'}")
    return EXIT_OK


def gc_live(name, meta, current):
    """(live state, may close idle) of an agent for gc, or (None, False) to keep it untouched."""
    sock = sessions.meta_socket(meta)
    if not sessions.in_current(meta, current):
        running = sessions.session_running(sock)
        if running is False:
            return "gone", False
        print(f"keep {name} (herdr session {sock} is {'running' if running else 'not checked'})")
        return None, False
    live = live_status(meta)
    if sock is None and current and live == "gone":
        elsewhere = sessions.alive_elsewhere(meta, current)
        if elsewhere is not False:
            print(f"keep {name} ({'alive in another herdr session' if elsewhere else 'other herdr sessions not checked'})")
            return None, False
    return live, True


def cmd_gc(args):
    require_herdr()
    cutoff = time.time() - args.older_than * 3600
    current = sessions.current_socket()
    for name, meta in iter_metas():
        d = os.path.join(str(core.agent_root()), name)
        mtime = os.path.getmtime(d)
        if switching(name):
            print(f"keep {name} (being relaunched on another Claude profile)")
            continue
        if meta is None:
            if mtime < cutoff:
                print(f"remove {name} (no meta)")
                if not args.dry_run:
                    shutil.rmtree(d, ignore_errors=True)
            continue
        live, own = gc_live(name, meta, current)
        if live is None:
            continue
        if live in ("gone",) and (meta.get("updated_at") or mtime) < cutoff:
            print(f"remove {name} ({meta.get('status')}, tab gone)")
            if not args.dry_run:
                shutil.rmtree(d, ignore_errors=True)
                if meta.get("session_id"):
                    launches_call("forget", meta["session_id"])
        elif own and live != "gone" and args.close_idle and live in ("idle", "done") \
                and (meta.get("updated_at") or mtime) < cutoff:
            print(f"close {name} (idle since before cutoff)")
            if not args.dry_run:
                close_agent(meta)
    if args.orphans:
        close_orphans(dry_run=args.dry_run, out=print)
    if args.artifacts:
        gc_artifacts(args)
    return EXIT_OK


def gc_artifacts(args):
    cwd = os.path.realpath(os.path.expanduser(args.cwd or os.getcwd()))
    current = artifacts.root_sid()
    for d in artifacts.old_session_dirs(cwd, args.older_than * 3600):
        if d.name == current:
            continue
        print(f"remove artifacts {d}")
        if not args.dry_run:
            shutil.rmtree(d, ignore_errors=True)
    gc_done_index(args, current)


def gc_done_index(args, current):
    base = done_index_dir()
    if not base.is_dir():
        return
    cutoff = time.time() - args.older_than * 3600
    for d in sorted(base.iterdir()):
        try:
            old = d.is_dir() and d.name != current and d.stat().st_mtime < cutoff
        except OSError:
            continue
        if old:
            print(f"remove done records {d}")
            if not args.dry_run:
                shutil.rmtree(d, ignore_errors=True)


def checked_path(value, what):
    if not value or not os.path.isabs(value):
        die(f"{what} must be an absolute path: {value!r}", EXIT_USAGE)
    path = os.path.normpath(value)
    if not os.path.exists(path):
        die(f"{what} does not exist: {path}", EXIT_USAGE)
    if artifacts.is_inside(path, core.agent_root()):
        die(f"{what} is inside the herdr-agents state directory ({core.agent_root()}), which is removed when "
            f"the tab closes; write it under ${artifacts.ENV_DIR} instead: {path}", EXIT_USAGE)
    return path


def parse_paths(items):
    paths = {}
    for item in items or []:
        name, eq, value = item.partition("=")
        if not eq or not PATH_NAME_RE.match(name):
            die(f"invalid --path {item!r} (expected NAME=ABSOLUTE_PATH)", EXIT_USAGE)
        paths[name] = checked_path(value, f"--path {name}")
    return paths


def done_record(meta, status, result_file, paths, env=None):
    env = os.environ if env is None else env
    return {
        "schema": DONE_SCHEMA,
        "agent_id": meta.get("id"),
        "kind": meta.get("kind"),
        "role": meta.get("role"),
        "agent": meta.get("agent"),
        "status": status,
        "result_file": result_file,
        "paths": paths,
        "at_ns": time.time_ns(),
        "session_id": meta.get("session_id"),
        "parent_session_id": meta.get("parent_session_id") or None,
        "root_session_id": meta.get("root_session_id") or env.get("HERDR_ROOT_SESSION_ID") or None,
        "parent_agent_id": meta.get("parent_agent_id"),
        "depth": meta.get("depth"),
        "cwd": meta.get("cwd"),
        "artifacts_dir": meta.get("artifacts_dir"),
        "model": meta.get("model"),
        "effort": meta.get("effort"),
        "herdr_socket": meta.get("herdr_socket") or None,
    }


def durable_record_paths(doc, env=None):
    aid = doc.get("agent_id")
    if not isinstance(aid, str) or not RECORD_ID_RE.match(aid):
        return []
    out = []
    if doc.get("artifacts_dir"):
        out.append(os.path.join(doc["artifacts_dir"], DONE_INDEX, f"{aid}.json"))
    root = doc.get("root_session_id")
    if isinstance(root, str) and RECORD_ID_RE.match(root):
        out.append(str(done_index_dir(env) / root / f"{aid}.json"))
    return out


def write_durable_records(doc, env=None):
    for path in durable_record_paths(doc, env):
        try:
            core.write_json(path, doc)
        except OSError as e:
            log(f"done record {path} not written: {e}")


def done_index_dir(env=None):
    return core.state_dir(env) / DONE_INDEX


def render_reports(directory):
    if core.env_off("HERDR_AGENTS_HTML"):
        return
    try:
        from .render.twins import render_missing
        render_missing(directory)
    except Exception as e:
        log(f"HTML pages in {directory} not created: {e!r}")


def cmd_done(args):
    d = os.environ.get("HERDR_AGENT_DIR")
    if not d:
        die("done works only inside an agent's tab (HERDR_AGENT_DIR is not set)", EXIT_USAGE)
    try:
        meta = core.read_json(os.path.join(d, "meta.json"))
    except (OSError, ValueError):
        die(f"no agent meta in {d}", EXIT_USAGE)
    if not meta.get("interactive"):
        die(f"{meta.get('id')} is not interactive: its final message is its result, `done` is not used", EXIT_USAGE)
    kind = meta.get("kind")
    allowed = policy.done_statuses(kind)
    if args.status not in allowed:
        die(f"status {args.status!r} is not allowed for kind {kind} (allowed: {', '.join(allowed)})", EXIT_USAGE)
    result_file = checked_path(args.result_file, "--result-file")
    if not os.path.isfile(result_file):
        die(f"--result-file is not a file: {result_file}", EXIT_USAGE)
    paths = parse_paths(args.path)
    fmt = artifacts.format_for(kind, args.status)
    if fmt:
        target = paths.get(fmt) or result_file
        problems = artifacts.validate_file(target, fmt)
        if problems:
            die(f"{target} does not follow the {fmt} format (docs/TASKS-FORMAT.md):\n- " + "\n- ".join(problems),
                EXIT_USAGE)
    render_reports(meta.get("artifacts_dir"))
    doc = done_record(meta, args.status, result_file, paths)
    core.write_json(os.path.join(d, DONE_FILE), doc)
    write_durable_records(doc)
    html_file = html_twin(result_file)
    shown = f"{result_file}, HTML page {html_file}" if html_file else result_file
    print(f"Done: status {args.status!r} recorded ({shown}). The tab will be closed by the parent agent; "
          f"nothing else to do.")
    return EXIT_OK


def cmd_artifacts(args):
    cwd = os.path.realpath(os.path.expanduser(args.cwd or os.getcwd()))
    if args.task:
        path = artifacts.task_dir(args.task, cwd=cwd)
    elif os.environ.get(artifacts.ENV_DIR):
        path = os.environ[artifacts.ENV_DIR]
        os.makedirs(path, exist_ok=True)
    else:
        sid = artifacts.root_sid()
        if not sid:
            die("no session id (HERDR_ROOT_SESSION_ID / CLAUDE_CODE_SESSION_ID unset); pass --task inside a "
                "Claude session", EXIT_USAGE)
        path = artifacts.root_dir(cwd, sid)
        path.mkdir(parents=True, exist_ok=True)
        artifacts.ensure_excluded(cwd)
    print(path)
    return EXIT_OK


def cmd_path(args):
    print(core.CLI_PATH)
    return EXIT_OK


def cmd_version(args):
    if args.json:
        print(json.dumps({"version": __version__, "integration": INTEGRATION}))
    else:
        print(f"herdr-agents {__version__} (integration {INTEGRATION})")
    return EXIT_OK
