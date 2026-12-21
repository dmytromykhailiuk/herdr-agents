import os
import shlex
import subprocess
import time

from .. import core
from . import common

INJECT_SOURCES = ("startup", "clear", "compact")
RESUME_SOURCE = "resume"
FINAL_STATUSES = ("done", "dead", "error", "closed", "no_result")
BUDGET_S = 2.0
PS_LEVELS = 4


def is_main_session(payload, env):
    if core.agent_depth(env) != 0 or common.is_sdk(env):
        return False
    return not payload.get("agent_id") and not payload.get("agent_type")


def export_line(cli):
    return f"export HERDR_AGENT={shlex.quote(cli)}\n"


def write_env_export(env, cli):
    path = env.get("CLAUDE_ENV_FILE")
    if not path or not core.in_herdr(env):
        return
    line = export_line(cli)
    try:
        with open(path, encoding="utf-8") as f:
            if line.strip() in (l.strip() for l in f):
                return
    except OSError:
        pass
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)


def orchestrator_kind(payload, env):
    from .. import policy
    kind = env.get("HERDR_AGENT_KIND")
    if not policy.is_orchestrator(kind) or not core.in_herdr(env) or not env.get("HERDR_AGENT_ID"):
        return None
    if common.is_sdk(env) or payload.get("agent_id"):
        return None
    return kind


def task_mode(payload, env):
    from .. import autonomy
    try:
        return autonomy.current(payload, env)
    except Exception as e:
        core.log(f"session-start autonomy: {e!r}")
        return autonomy.INTERACTIVE


def is_spawned_session(payload, env):
    if core.agent_depth(env) < 1 or common.is_sdk(env) or not env.get("HERDR_AGENT_ID"):
        return False
    return not payload.get("agent_id") and not payload.get("agent_type")


def live_children(payload, env):
    if not core.in_herdr(env):
        return []
    if is_main_session(payload, env):
        sid = payload.get("session_id") or env.get("CLAUDE_CODE_SESSION_ID")
        if not sid:
            return []

        def is_child(meta):
            return meta.get("root_session_id") == sid and not meta.get("parent_agent_id")
    elif is_spawned_session(payload, env):
        own = env["HERDR_AGENT_ID"]

        def is_child(meta):
            return meta.get("parent_agent_id") == own
    else:
        return []
    from ..results import iter_metas
    return [m for _name, m in iter_metas()
            if m and m.get("id") and is_child(m) and not m.get("closed") and m.get("status") not in FINAL_STATUSES]


def children_context(children, cli):
    listed = ", ".join(f"{m['id']} ({m.get('role') or '?'}, {m.get('status') or '?'})" for m in children)
    return (f"Live sub-agents of this session (their background waits ended with the previous process): {listed}; "
            f'run "{cli} wait <id> --close" in the background to collect each result.')


def inject_resume(payload, env, cli):
    children = live_children(payload, env)
    if children:
        common.emit({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                            "additionalContext": children_context(children, cli)}})


def inject(payload, env, cli):
    source = payload.get("source", "startup")
    if source == RESUME_SOURCE:
        inject_resume(payload, env, cli)
        return
    if source not in INJECT_SOURCES:
        return
    kind = orchestrator_kind(payload, env)
    if kind:
        from ..context import kind_context
        text = kind_context(kind, env=env, cli=cli, autonomy=task_mode(payload, env))
    elif is_main_session(payload, env):
        from ..context import build_context
        text = build_context(env=env, cli_path=cli, autonomy=task_mode(payload, env))
    else:
        return
    if text:
        common.emit({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}})


def is_claude(argv0):
    return os.path.basename(argv0 or "") == "claude"


def claude_args(argv):
    if not argv:
        return None
    if is_claude(argv[0]):
        return list(argv[1:])
    if len(argv) > 1 and os.path.basename(argv[0]).startswith(("node", "bun")) and is_claude(argv[1]):
        return list(argv[2:])
    return None


def argv_from_herdr(pane_id, timeout):
    from ..herdr import HerdrError, process_info
    try:
        info = process_info(pane_id, timeout=max(timeout, 0.1))
    except HerdrError:
        return None
    for proc in info.get("foreground_processes") or []:
        if not isinstance(proc, dict):
            continue
        argv = proc.get("argv")
        if isinstance(argv, list) and (is_claude(proc.get("name")) or claude_args(argv) is not None):
            args = claude_args(argv)
            return args if args is not None else list(argv[1:])
    return None


def ps_field(pid, field, timeout):
    try:
        p = subprocess.run(["ps", "-o", f"{field}=", "-p", str(pid)], capture_output=True, text=True,
                           timeout=max(timeout, 0.1))
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


def argv_from_ps(deadline):
    pid = os.getppid()
    for _ in range(PS_LEVELS):
        if pid <= 1 or time.monotonic() >= deadline:
            return None
        args = ps_field(pid, "args", deadline - time.monotonic())
        try:
            argv = shlex.split(args)
        except ValueError:
            argv = args.split()
        found = claude_args(argv)
        if found is not None:
            return found
        try:
            pid = int(ps_field(pid, "ppid", deadline - time.monotonic()) or 0)
        except ValueError:
            return None
    return None


def should_record(payload, env):
    return (core.in_herdr(env) and env.get("HERDR_PANE_ID") and not env.get("HERDR_AGENT_ID")
            and not common.is_sdk(env) and not core.env_off("HERDR_AGENTS_RECORD", env=env)
            and payload.get("session_id"))


def record(payload, env, started):
    if not should_record(payload, env):
        return
    deadline = started + BUDGET_S
    pane_id = env["HERDR_PANE_ID"]
    argv = argv_from_herdr(pane_id, deadline - time.monotonic())
    if argv is None:
        argv = argv_from_ps(deadline)
    if argv is None:
        return
    config_dir = env.get("CLAUDE_CONFIG_DIR") or ""
    if config_dir and os.path.realpath(os.path.expanduser(config_dir)) == os.path.realpath(core.home() / ".claude"):
        config_dir = ""
    from .. import launches
    launches.record_session(
        payload["session_id"], argv, payload.get("cwd") or os.getcwd(),
        pane_id=pane_id, workspace_id=env.get("HERDR_WORKSPACE_ID"), tab_id=env.get("HERDR_TAB_ID"),
        tab_env={"CLAUDE_CONFIG_DIR": config_dir} if config_dir else None,
        claude_config_dir=config_dir or None, session_env=env,
    )


def run(env):
    started = time.monotonic()
    if common.hooks_off(env):
        return
    payload = common.parse_payload(common.read_stdin())
    if payload is None:
        return
    cli = common.cli_path()
    for step in (lambda: write_env_export(env, cli), lambda: inject(payload, env, cli),
                 lambda: record(payload, env, started)):
        try:
            step()
        except Exception as e:
            core.log(f"session-start: {e!r}")


def main(argv=None):
    try:
        run(os.environ)
    except Exception as e:
        core.log(f"session-start: {e!r}")
    return 0
