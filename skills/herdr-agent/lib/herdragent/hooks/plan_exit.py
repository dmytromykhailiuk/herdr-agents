import os
import re
import time

from .. import core
from . import common

MARKER_DIR = "plan-approvals"
MARKER_TTL_S = 30 * 60
CLOCK_SKEW_S = 60
SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def marker_path(session_id, env=None):
    if not isinstance(session_id, str) or not SESSION_RE.match(session_id):
        return None
    return core.state_dir(env) / MARKER_DIR / f"{session_id}.json"


def write_marker(session_id, plan_path, env=None, now=None):
    path = marker_path(session_id, env)
    if path is None:
        raise core.CliError(f"invalid session id {session_id!r}", core.EXIT_USAGE)
    core.write_json(path, {"plan_path": str(plan_path), "at": time.time() if now is None else now}, mode=0o600)
    return path


def take_marker(session_id, env=None, now=None):
    path = marker_path(session_id, env)
    if path is None or not path.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8")
        path.unlink()
    except OSError:
        return None
    data = common.parse_payload(raw)
    if not isinstance(data, dict) or not isinstance(data.get("plan_path"), str):
        return None
    at = data.get("at")
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return None
    age = (time.time() if now is None else now) - at
    if age > MARKER_TTL_S or age < -CLOCK_SKEW_S:
        return None
    return data


def decide(payload, env):
    if core.env_off("HERDR_AGENTS_AUTO_ALLOW", env=env) or payload.get("tool_name", "ExitPlanMode") != "ExitPlanMode":
        return None
    marker = take_marker(payload.get("session_id"), env)
    if marker is None:
        return None
    tool_input = payload.get("tool_input")
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "permissionDecisionReason": f"plan approved in the planner's tab: {marker['plan_path']}",
        "updatedInput": tool_input if isinstance(tool_input, dict) else {},
    }}


def main(argv=None):
    env = os.environ
    try:
        if common.hooks_off(env):
            return 0
        payload = common.parse_payload(common.read_stdin())
        if payload is None:
            return 0
        out = decide(payload, env)
        if out is not None:
            common.emit(out)
    except Exception as e:
        core.log(f"pre-exit-plan: {e!r}")
    return 0
