import os
import re
import time

from .. import core
from . import common

DEFAULT_PASSTHROUGH = "claude-code-guide,statusline-setup"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_MODELS = {"explore": "haiku", "plan": "opus"}
PROMPT_MAX_AGE_S = 7 * 24 * 3600

ALLOWED_SUBCOMMANDS = frozenset(("run", "spawn", "wait", "send", "status", "result", "list", "screen", "close", "gc",
                                 "path", "version", "done", "artifacts", "review"))
PLAN_MODE_READ = frozenset(("wait", "status", "result", "list", "screen", "path", "version"))
PLAN_MODE_KINDS = frozenset(("planner", "research"))
WRITE_TOOLS = frozenset(("Edit", "Write", "MultiEdit", "NotebookEdit"))
WRITE_PATH_KEYS = {"NotebookEdit": "notebook_path"}
UNQUOTED_FORBIDDEN = set(";&|<>()`\n\r")
VAR_RE = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*\})")
CLI_VAR_RE = re.compile(r"^\$(?:HERDR_AGENT|\{HERDR_AGENT\})$")

VAULT_CLI_SUFFIX = "/skills/vault/bin/vault"
VAULT_PLUGIN_DIRS = ("cache", "marketplaces")
VAULT_COMMON_FLAGS = frozenset(("--cwd", "--project", "--vault-dir"))
VAULT_READ_FLAGS = {
    "guardrails": VAULT_COMMON_FLAGS | {"--paths", "--format", "--budget"},
    "search": VAULT_COMMON_FLAGS | {"--type", "--code", "--all", "--limit", "--no-stale"},
    "lessons": VAULT_COMMON_FLAGS | {"--audience", "--limit", "--format", "--proposals", "--no-harness"},
    "resolve": VAULT_COMMON_FLAGS,
    "covering": VAULT_COMMON_FLAGS | {"--format", "--limit"},
    "status": VAULT_COMMON_FLAGS,
}

VAULT_SEARCH_RE = re.compile(r"^\s*Operation:\s*search\b", re.IGNORECASE | re.MULTILINE)

ALLOW_REASON = "herdr-agent (herdr-agents plugin)"


def deny_reason(command):
    return ("Inside Herdr, sub-agents run through herdr-agent, not the Agent tool (this includes plan mode). "
            "Run this Bash command instead (run_in_background: true; one Bash call per agent for parallel work): "
            f"{command}. The explore/plan roles are read-only (Edit/Write/NotebookEdit disabled) and are the "
            "plan-mode equivalents of the built-in Explore/Plan agents. Its stdout is the agent's final report.")


def passthrough_types(env):
    raw = env.get("HERDR_AGENTS_PASSTHROUGH")
    raw = DEFAULT_PASSTHROUGH if raw is None else raw
    return {t.strip() for t in raw.split(",") if t.strip()}


def should_redirect(tool_input, env):
    if not core.in_herdr(env) or not env.get("HERDR_WORKSPACE_ID"):
        return False
    if core.env_off("HERDR_AGENTS_REDIRECT", env=env) or common.is_sdk(env):
        return False
    if core.agent_depth(env) != 0 and not may_delegate(env):
        return False
    return (tool_input.get("subagent_type") or "") not in passthrough_types(env)


def may_delegate(env):
    from .. import policy
    return bool(policy.allowed_children(policy.parent_kind(env)))


def role_args(subagent_type, env):
    from ..roles import sanitize_role
    t = (subagent_type or "").strip()
    if t == "Explore":
        return "explore", ["explore"]
    if t == "Plan":
        if env.get("HERDR_AGENT_KIND"):
            return "plan", ["plan"]
        if core.agent_depth(env) + 1 < core.max_depth(env):
            return "plan", ["plan", "--delegate"]
        return "plan", ["plan"]
    if not t or t == "general-purpose":
        return "general", ["general"]
    role = sanitize_role(t.rsplit(":", 1)[-1])
    return role, [role, "--agent", t]


def safe_name(value):
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or ""))[:96].strip("._")
    if not name:
        import uuid
        name = uuid.uuid4().hex
    return name


def write_prompt(payload, tool_input, env):
    prompt = tool_input.get("prompt")
    prompt = prompt if isinstance(prompt, str) else ""
    path = core.state_dir(env) / "prompts" / f"{safe_name(payload.get('tool_use_id'))}.md"
    core.atomic_write(path, prompt, mode=0o600)
    prune_prompts(path.parent, keep=path)
    return str(path)


def prune_prompts(directory, keep=None, max_age_s=PROMPT_MAX_AGE_S, now=None):
    cutoff = (time.time() if now is None else now) - max_age_s
    removed = []
    for old in directory.glob("*.md"):
        try:
            if old != keep and old.stat().st_mtime < cutoff:
                old.unlink()
                removed.append(old.name)
        except OSError:
            pass
    return removed


def pre_agent(payload, env):
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict) or not should_redirect(tool_input, env):
        return
    import shlex
    role, args = role_args(tool_input.get("subagent_type"), env)
    if role == "vault-reviewer" or (
            role == "vault-keeper" and payload.get("permission_mode") == "plan"
            and VAULT_SEARCH_RE.search(str(tool_input.get("prompt") or ""))):
        args.append("--read-only")
    model = tool_input.get("model")
    model = model.strip() if isinstance(model, str) and model.strip() else DEFAULT_MODELS.get(role)
    if model:
        args += ["--model", model]
    effort = tool_input.get("effort")
    if isinstance(effort, str) and effort.strip().lower() in EFFORTS:
        args += ["--effort", effort.strip().lower()]
    prompt_file = write_prompt(payload, tool_input, env)
    command = " ".join([shlex.quote(common.cli_path()), "run", *(shlex.quote(a) for a in args),
                        "--prompt-file", shlex.quote(prompt_file)])
    common.emit({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": deny_reason(command),
    }})


def has_unsafe_syntax(command):
    quote = None
    i, n = 0, len(command)
    while i < n:
        c = command[i]
        if quote == "'":
            if c == "'":
                quote = None
            i += 1
            continue
        if c == "\\":
            if quote is None and i + 1 < n and command[i + 1] in "\n\r":
                i += 2
                continue
            i += 2
            continue
        if c == "$":
            m = VAR_RE.match(command, i)
            if not m:
                return True
            i = m.end()
            continue
        if c == "`":
            return True
        if quote == '"':
            if c == '"':
                quote = None
        elif c in "'\"":
            quote = c
        elif c in UNQUOTED_FORBIDDEN:
            return True
        i += 1
    return quote is not None


def resolve_argv0(token, env):
    import shutil
    if CLI_VAR_RE.match(token):
        token = env.get("HERDR_AGENT") or common.cli_path()
    if "$" in token:
        return None
    if token.startswith("~"):
        home = env.get("HOME") or str(core.home())
        if token == "~" or token.startswith("~/"):
            token = home + token[1:]
        else:
            return None
    if "/" not in token:
        token = shutil.which(token, path=env.get("PATH")) or ""
        if not token:
            return None
    return os.path.realpath(token)


PLAN_MODE_PERMISSION_MODES = frozenset(("", "auto", "default", "plan"))


def parse_cli(argv):
    import contextlib
    import io

    from ..cli import build_parser, split_extra
    args, extra = split_extra(list(argv))
    sink = io.StringIO()
    try:
        with contextlib.redirect_stderr(sink), contextlib.redirect_stdout(sink):
            ns = build_parser().parse_args(args)
    except SystemExit:
        return None, extra
    return ns, extra


def plan_mode_allows(sub, args):
    ns, extra = parse_cli([sub, *args])
    if ns is None or ns.cmd != sub:
        return False
    if sub in PLAN_MODE_READ:
        return True
    if sub not in ("run", "spawn") or extra:
        return False
    if (ns.permission_mode or "") not in PLAN_MODE_PERMISSION_MODES:
        return False
    from .. import policy
    from ..roles import is_read_only
    explicit = getattr(ns, "kind", None)
    try:
        kind = policy.infer_kind(ns.role, ns.agent, ns.read_only, explicit, ns.delegate)
    except core.CliError:
        return False
    if kind in PLAN_MODE_KINDS:
        return True
    role = ns.role or ns.agent
    return bool(role or ns.read_only) and is_read_only(role or "", ns.read_only, explicit)


def _inside(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


def vault_trusted_roots(env):
    config = os.path.realpath(str(core.claude_config_dir(env)))
    return [os.path.join(config, "plugins", kind, "agent-vault") for kind in VAULT_PLUGIN_DIRS]


def vault_untrusted_dirs(payload, env):
    dirs = {payload.get("cwd"), env.get("CLAUDE_PROJECT_DIR")}
    return {os.path.realpath(d) for d in dirs if isinstance(d, str) and d.startswith("/")}


def vault_flags_allowed(sub, args):
    allowed = VAULT_READ_FLAGS[sub]
    return all(not a.startswith("-") or a.split("=", 1)[0] in allowed for a in args)


def vault_read_allowed(argv, payload, env):
    if env.get("HERDR_AGENT_READ_ONLY") != "1" or len(argv) < 2 or argv[1] not in VAULT_READ_FLAGS:
        return False
    if not vault_flags_allowed(argv[1], argv[2:]):
        return False
    path = argv[0]
    if not path.startswith("/") or not path.endswith(VAULT_CLI_SUFFIX) or ".." in path.split("/"):
        return False
    real = os.path.realpath(path)
    if not real.endswith(VAULT_CLI_SUFFIX) or not os.path.isfile(real):
        return False
    if not any(_inside(real, root) for root in vault_trusted_roots(env)):
        return False
    untrusted = vault_untrusted_dirs(payload, env)
    if not untrusted:
        return False
    invoked = os.path.normpath(path)
    return not any(_inside(p, d) for d in untrusted for p in (invoked, real))


def gc_allowed(args):
    ns, extra = parse_cli(["gc", *args])
    if ns is None or ns.cmd != "gc" or extra:
        return False
    return not ns.artifacts or ns.dry_run


ARTIFACTS_VAR_RE = re.compile(r"^\$(?:HERDR_ARTIFACTS_DIR|\{HERDR_ARTIFACTS_DIR\})(?=/)")


def review_option_values(args, name):
    values = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == name:
            if i + 1 >= len(args):
                return None
            values.append(args[i + 1])
            i += 2
            continue
        if a.startswith(name + "="):
            values.append(a[len(name) + 1:])
        i += 1
    return values


def review_out_value(args):
    values = review_option_values(args, "--out")
    return values[0] if values and len(values) == 1 else None


def review_repo_inside_cwd(args, cwd):
    repos = review_option_values(args, "--repo")
    if repos is None:
        return False
    if not repos:
        return True
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        return False
    from ..artifacts import is_inside
    for repo in repos:
        if not repo or "$" in repo or repo.startswith(("~", "-")):
            return False
        if not is_inside(os.path.join(cwd, repo), cwd):
            return False
    return True


def review_allowed(args, env, cwd=None):
    root = artifacts_root(env)
    value = review_out_value(args)
    if root is None or not value:
        return False
    value = ARTIFACTS_VAR_RE.sub(lambda _m: env.get("HERDR_ARTIFACTS_DIR", ""), value, count=1)
    if "$" in value or not value.startswith("/") or ".." in value.split("/"):
        return False
    from ..artifacts import is_inside
    if not (is_inside(os.path.abspath(os.path.expanduser(value)), root) and is_inside(value, root)):
        return False
    expose = review_option_values(args, "--expose")
    if expose is None or any(v != "off" for v in expose):
        return False
    return review_repo_inside_cwd(args, cwd)


def bash_allowed(payload, env):
    if core.env_off("HERDR_AGENTS_AUTO_ALLOW", env=env):
        return False
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command.strip() or has_unsafe_syntax(command):
        return False
    import shlex
    try:
        argv = shlex.split(command.replace("\\\n", " "))
    except ValueError:
        return False
    if len(argv) < 2:
        return False
    if vault_read_allowed(argv, payload, env):
        return True
    resolved = resolve_argv0(argv[0], env)
    if not resolved or resolved not in common.cli_realpaths():
        return False
    sub = argv[1]
    if sub not in ALLOWED_SUBCOMMANDS:
        return False
    if sub == "gc" and not gc_allowed(argv[2:]):
        return False
    if sub == "review" and not review_allowed(argv[2:], env, payload.get("cwd")):
        return False
    if payload.get("permission_mode") == "plan":
        return plan_mode_allows(sub, argv[2:])
    return True


def guards_bash(env):
    kind = env.get("HERDR_AGENT_KIND")
    if not kind:
        return False
    from .. import policy
    return policy.guards_bash(kind) and not core.env_off("HERDR_AGENTS_BASH_GUARD", env=env)


def bash_guard_reason(payload, env):
    kind = env.get("HERDR_AGENT_KIND")
    prefix = f"Orchestrator Bash guard ({kind}): "
    if payload is None:
        return prefix + "unreadable hook payload; the guard fails closed."
    tool_input = payload.get("tool_input")
    if payload.get("tool_name") == "Monitor" and isinstance(tool_input, dict) and "command" not in tool_input:
        return None
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return prefix + "the payload has no command string; the guard fails closed."
    from . import bash_guard
    return bash_guard.check(command, env, kind, payload.get("cwd"))


def pre_bash(raw, env):
    payload = None
    if guards_bash(env):
        try:
            payload = common.parse_payload(raw)
            reason = bash_guard_reason(payload, env)
        except Exception as e:
            core.log(f"pre-bash guard: {e!r}")
            reason = (f"Orchestrator Bash guard ({env.get('HERDR_AGENT_KIND')}): the guard failed; "
                      "the command is refused.")
        if reason:
            common.emit({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }})
            return
    if "herdr-agent" not in raw and "HERDR_AGENT" not in raw and VAULT_CLI_SUFFIX not in raw:
        return
    if payload is None:
        payload = common.parse_payload(raw)
    if payload is None or payload.get("tool_name") == "Monitor" or not bash_allowed(payload, env):
        return
    common.emit({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "permissionDecisionReason": ALLOW_REASON,
    }})


def write_target(payload):
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    value = tool_input.get(WRITE_PATH_KEYS.get(payload.get("tool_name"), "file_path"))
    return value if isinstance(value, str) and value else None


def artifacts_root(env):
    from ..artifacts import DIRNAME, ENV_DIR
    value = env.get(ENV_DIR) or ""
    if not os.path.isabs(value):
        return None
    real = os.path.realpath(value)
    return real if DIRNAME in real.split(os.sep) else None


def write_decision(payload, env):
    root = artifacts_root(env)
    if root is None:
        return "deny", ("Orchestrators may write files only inside their artifacts directory, and "
                        "HERDR_ARTIFACTS_DIR is not set. Delegate code changes to a writer agent.")
    target = write_target(payload)
    if target is None or not os.path.isabs(target):
        return "deny", f"Orchestrators may write only absolute paths inside {root}."
    from ..artifacts import is_inside
    if not is_inside(target, root):
        return "deny", (f"Orchestrators may write only inside the artifacts directory {root}; "
                        f"{target} is outside it. Delegate code changes to a writer agent.")
    from .. import policy
    kind = env.get("HERDR_AGENT_KIND")
    rel = os.path.relpath(os.path.realpath(target), root).replace(os.sep, "/")
    if not policy.write_scope_allows(kind, rel):
        return "deny", (f"The implementer may write only prompts/ and implementation-<n>.md inside {root}; "
                        f"{target} is not one of them. Delegate code changes to a writer agent.")
    return "allow", f"orchestrator artifacts directory ({ALLOW_REASON})"


def guards_writes(env):
    from .. import policy
    return policy.is_orchestrator(env.get("HERDR_AGENT_KIND"))


def pre_write(raw, env):
    if not guards_writes(env):
        return
    try:
        payload = common.parse_payload(raw)
        if payload is None:
            decision, reason = "deny", "Unreadable hook payload; the orchestrator write guard fails closed."
        else:
            decision, reason = write_decision(payload, env)
    except Exception as e:
        core.log(f"pre-write: {e!r}")
        decision, reason = "deny", "The orchestrator write guard failed; writing is refused."
    if decision == "allow" and core.env_off("HERDR_AGENTS_AUTO_ALLOW", env=env):
        return
    common.emit({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason,
    }})


def pre_ask(raw, env):
    kind = env.get("HERDR_AGENT_KIND") or ""
    if not kind:
        return
    from .. import autonomy
    try:
        payload = common.parse_payload(raw)
        mode = autonomy.current(payload, env)
    except Exception as e:
        core.log(f"pre-ask: {e!r}")
        return
    if autonomy.may_ask(kind, mode):
        return
    common.emit({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": autonomy.ASK_DENY_REASON,
    }})


def main(argv=None):
    argv = list(argv or [])
    name = argv[0] if argv else ""
    env = os.environ
    try:
        if common.hooks_off(env):
            return 0
        raw = common.read_stdin()
        if name == "pre-bash":
            pre_bash(raw, env)
        elif name == "pre-write":
            pre_write(raw, env)
        elif name == "pre-ask":
            pre_ask(raw, env)
        elif name == "pre-agent":
            payload = common.parse_payload(raw)
            if payload is not None:
                pre_agent(payload, env)
        else:
            return 1
    except Exception as e:
        core.log(f"{name or 'pre-tool'}: {e!r}")
    return 0
