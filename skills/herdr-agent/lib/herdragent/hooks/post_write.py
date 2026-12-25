import os

from .. import core
from . import common

MARKER = ".agent-session"
SHOW = ("HTML version of this report for the user: {twin} (updated on every edit). Whenever you show the user "
        "where this report is, print this path on its own line instead of the .md path.")
INTERACTIVE = " Keep passing the .md path to `done` and to other agents."


def written_path(payload):
    for key, field in (("tool_response", "filePath"), ("tool_input", "file_path")):
        part = payload.get(key)
        value = part.get(field) if isinstance(part, dict) else None
        if isinstance(value, str) and value:
            return value
    return None


def post_write(raw, env):
    if MARKER not in raw:
        return
    path = written_path(common.parse_payload(raw) or {})
    if path is None:
        return
    from ..render import twins
    if not twins.is_report(path):
        return
    existed = os.path.lexists(twins.twin_path(path))
    twin = twins.render_file(path)
    if twin is None or existed:
        return
    text = SHOW.format(twin=twin)
    if env.get("HERDR_AGENT_INTERACTIVE") == "1":
        text += INTERACTIVE
    common.emit({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}})


def main(argv=None):
    env = os.environ
    try:
        if not common.hooks_off(env) and not core.env_off("HERDR_AGENTS_HTML", env=env):
            post_write(common.read_stdin(), env)
    except Exception as e:
        core.log(f"post-write: {e!r}")
    return 0
