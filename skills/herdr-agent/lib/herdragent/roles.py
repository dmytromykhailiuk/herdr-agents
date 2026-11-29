import re
import shlex

from . import core, policy

READ_ONLY_ROLES = ("explore", "plan")
READONLY_DISALLOWED = ("Edit", "Write", "NotebookEdit", "Agent", "Task", "EnterPlanMode", "ExitPlanMode")
WORKER_DISALLOWED = ("Edit", "Write", "NotebookEdit")
ORCHESTRATOR_DISALLOWED = ("Edit", "NotebookEdit")
DISALLOWED_FLAGS = ("--disallowedTools", "--disallowed-tools")

SYSTEM_PROMPT = (
    "You are a delegated sub-agent running in a separate Herdr tab, started by an "
    "orchestrating Claude session. Work autonomously on the task you are given. "
    "Your final message of each turn is captured verbatim and returned to the "
    "orchestrator, which cannot see your tool calls or intermediate output. Make "
    "that final message a complete, self-contained report: the answer or findings, "
    "relevant file paths and line numbers, what you changed, and anything left "
    "undone. Do not end a turn with a question unless you truly cannot proceed; "
    "state your assumptions instead. Do not leave background tasks running when "
    "you finish."
)

READONLY_PROMPT = (
    "This is read-only research: never modify files or any other state. Do not edit or create project "
    "files, install packages, commit, push or run commands that write; file-editing tools are disabled. "
    "Report your findings with file paths and line numbers."
)

PLAN_PROMPT = (
    "Your job is to plan, not to implement: return a step-by-step plan, the critical files to change, "
    "the trade-offs and the risks. "
    "Respect the project's guardrails (conventions, architecture constraints, accepted ADRs). "
    "For the files the plan touches, run the exact command from the \"Guardrails CLI:\" line of your "
    "session context (substitute the files; read-only); skip it when that line is absent. "
    "Name each applicable guardrail and how the plan complies. "
    "Flag any step that needs a new ADR or a convention change as a proposal for the user, "
    "never as a silent deviation."
)

DELEGATE_TEMPLATE = (
    "You may split your work and delegate read-only subtasks (research, code exploration, analysis, "
    "option evaluation) to your own sub-agents with `{cli} run <role>` (role `explore` for read-only "
    "research, `plan` for read-only planning; see the herdr-agent skill; one background Bash call per "
    "parallel agent). Pick model and effort per subtask by the model/effort guidance in the herdr-agent "
    "skill. Your sub-agents cannot delegate further and must not edit project files: say so in their "
    "prompts. Give each a self-contained prompt and ask for a short summary plus file paths. Combine their "
    "results into your own final report. Delegate only when it pays off (broad or parallelizable work); do "
    "small parts yourself."
)


WRITER_PROMPT = (
    "You are a writer: you edit project files for the task you are given. Do not delegate and do not start "
    "sub-agents. Touch only the files the task names; when parallel writers share contracts, follow them "
    "exactly. Do not leave comments in code, except where the implementation is truly non-obvious and the "
    "comment explains why this solution was chosen over a simpler one. Do not commit, push or bump versions "
    "unless the task says so. End with the list of changed files (absolute paths) and a `## Decisions` "
    "section, one line per decision."
)

INTERACTIVE_TEMPLATE = (
    "You are an interactive orchestrator running in a separate Herdr tab, started by a parent Claude session. "
    "You talk to the user directly in this tab: ask with AskUserQuestion (one plain sentence of context, "
    "concrete options), write user-facing text in the user's language (as their own instructions set it), and never expect the parent to answer for the "
    "user. Ending a turn or asking a question does not finish your task, and the parent does not see your "
    "messages. You finish only by running `{cli} done --status <STATUS> --result-file <ABSOLUTE_PATH> "
    "[--path <name>=<ABSOLUTE_PATH>]...` after writing your result file; allowed statuses: {statuses}. "
    "Write result files under $HERDR_ARTIFACTS_DIR, never inside the herdr-agents state directory. The parent "
    "receives only the status and the paths, so put everything it or the next agent needs into those files. "
    "Do not leave background tasks running when you finish."
)

ORCHESTRATOR_DELEGATE_TEMPLATE = (
    "You do not do the task work yourself: you do not edit project files and you do not write files outside "
    "$HERDR_ARTIFACTS_DIR (not through the shell either). Delegate the work to sub-agents with "
    "`{cli} run <role> --kind <kind> ...` (one background Bash call per parallel agent; see the herdr-agent "
    "skill for model/effort guidance). Kinds you may launch: {kinds}; any other kind is rejected. Give each "
    "sub-agent a self-contained prompt with the shared contracts it needs and ask for a short summary plus "
    "file paths. Parallel writers must work on non-overlapping files."
)


def _cli(cli_path=None):
    path = cli_path if cli_path is not None else core.CLI_PATH
    return shlex.quote(path) if path else "herdr-agent"


def delegate_prompt(cli_path=None):
    return DELEGATE_TEMPLATE.format(cli=_cli(cli_path))


def interactive_prompt(kind, cli_path=None):
    return INTERACTIVE_TEMPLATE.format(cli=_cli(cli_path), statuses=", ".join(policy.done_statuses(kind)))


def orchestrator_delegate_prompt(kind, cli_path=None):
    kinds = policy.allowed_children(kind)
    return ORCHESTRATOR_DELEGATE_TEMPLATE.format(cli=_cli(cli_path), kinds=", ".join(kinds) if kinds else "none")


DELEGATE_PROMPT = delegate_prompt()


def sanitize_role(role):
    r = re.sub(r"[^a-z0-9-]+", "-", (role or "").lower())
    r = re.sub(r"-{2,}", "-", r).strip("-")
    r = re.sub(r"^[^a-z]+", "", r)
    return (r[:24].rstrip("-")) or "agent"


def is_read_only(role, read_only=False, kind=None):
    if kind is not None:
        return bool(read_only) or kind == policy.READONLY
    return bool(read_only) or sanitize_role(role) in READ_ONLY_ROLES


def system_prompt(role, read_only=False, delegate=False, cli_path=None, kind=None, interactive=False):
    parts = [interactive_prompt(kind, cli_path) if interactive else SYSTEM_PROMPT]
    if is_read_only(role, read_only, kind):
        parts.append(READONLY_PROMPT)
    if sanitize_role(role) == "plan" and kind in (None, policy.READONLY):
        parts.append(PLAN_PROMPT)
    if kind == policy.WRITER:
        parts.append(WRITER_PROMPT)
    if policy.is_orchestrator(kind):
        parts.append(orchestrator_delegate_prompt(kind, cli_path))
    elif delegate:
        parts.append(delegate_prompt(cli_path))
    return " ".join(parts)


def disallowed_for(role, read_only=False, kind=None, env=None, kind_inferred=False):
    if is_read_only(role, read_only, kind):
        return READONLY_DISALLOWED
    if kind == policy.WORKER and not kind_inferred and not policy.legacy_policy(env):
        return WORKER_DISALLOWED
    if policy.is_orchestrator(kind):
        return ORCHESTRATOR_DISALLOWED
    return ()


def split_tool_list(value):
    items, depth, cur = [], 0, ""
    for ch in value:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            items.append(cur)
            cur = ""
        else:
            cur += ch
    items.append(cur)
    return [i.strip() for i in items if i.strip()]


def extract_disallowed(user_args):
    """(user args without any --disallowedTools option, the tools those options listed)."""
    rest, tools = [], []
    i = 0
    while i < len(user_args):
        a = user_args[i]
        flag, _, inline = a.partition("=")
        if flag in DISALLOWED_FLAGS:
            if inline or "=" in a:
                tools += split_tool_list(inline)
                i += 1
                continue
            i += 1
            while i < len(user_args) and not user_args[i].startswith("-"):
                tools += split_tool_list(user_args[i])
                i += 1
            continue
        rest.append(a)
        i += 1
    return rest, tools


def merge_disallowed(base, user_args):
    """Merge our disallowed tools with the user's into one comma-joined --disallowedTools."""
    rest, user_tools = extract_disallowed(user_args)
    merged = []
    for t in list(base) + user_tools:
        if t not in merged:
            merged.append(t)
    return rest, merged


def has_permission_override(user_args):
    return any(a == "--permission-mode" or a.startswith("--permission-mode=")
               or a == "--dangerously-skip-permissions" for a in user_args)


def build_claude_args(*, settings_path, session_id, name, role, model=None, effort=None,
                      permission_mode="auto", read_only=False, agent=None, delegate=False,
                      no_system_prompt=False, user_args=(), cli_path=None, kind=None, interactive=False,
                      env=None, kind_inferred=False):
    user_args = list(user_args)
    args = ["--settings", settings_path, "--session-id", session_id, "--name", name]
    if agent:
        args += ["--agent", agent]
    if model:
        args += ["--model", model]
    if effort:
        args += ["--effort", effort]
    if permission_mode and not has_permission_override(user_args):
        args += ["--permission-mode", permission_mode]
    base = disallowed_for(role, read_only, kind, env, kind_inferred)
    if base:
        user_args, disallowed = merge_disallowed(base, user_args)
        args += ["--disallowedTools", ",".join(disallowed)]
    if not no_system_prompt:
        args += ["--append-system-prompt", system_prompt(role, read_only, delegate, cli_path, kind, interactive)]
    return args + user_args
