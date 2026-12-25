import os
import re
import shlex
from pathlib import Path

from . import core

PLACEHOLDER = "{{HERDR_AGENT}}"
SKILL_PATH_PLACEHOLDER = "{{SKILL_PATH}}"
REFERENCE_HEADING = "## Reference"
REFERENCE_RE = re.compile(r"(?m)^## Reference[ \t]*$")
INLINE_LIMIT = 10_000
CONTEXT_BUDGET = 8_000
PREVIEW_CHARS = 2_000
SECTION_RE = re.compile(r"(?m)^#{1,3} ")

_LIB_PKG = Path(__file__).resolve().parent
ORCHESTRATOR_SKILL = _LIB_PKG.parents[2] / "orchestrator" / "SKILL.md"
DEFAULT_CLI = _LIB_PKG.parents[1] / "bin" / "herdr-agent"
TASKS_FORMAT = _LIB_PKG.parents[3] / "docs" / "TASKS-FORMAT.md"
PLAN_APPROVED_LINE = "The plan was approved in the planner's tab: <plan path>"
MODE_HINT = ("Leaving plan mode restores the mode from just before it: if the user's earlier mode (e.g. auto) was "
             "lost, suggest they press shift+tab.")


def default_cli_path():
    return core.CLI_PATH or str(DEFAULT_CLI)


def shell_cli(cli_path):
    return shlex.quote(str(cli_path))


def strip_frontmatter(text):
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            text = text[end + 4:]
    return text.strip()


def skill_file(skill_path=None):
    return Path(skill_path) if skill_path else ORCHESTRATOR_SKILL


def core_part(body):
    m = REFERENCE_RE.search(body)
    return body[:m.start()].rstrip() if m else body


def orchestrator_body(cli_path=None, skill_path=None):
    path = skill_file(skill_path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    body = core_part(strip_frontmatter(text))
    return (body.replace(PLACEHOLDER, shell_cli(cli_path or default_cli_path()))
            .replace(SKILL_PATH_PLACEHOLDER, str(path.resolve())))


def planner_lines(cli):
    return [
        f"- With the orchestrator on, plan mode goes to the Planner: `{cli} run planner "
        "--agent herdr-agents:planner-orchestrator --kind planner --task <slug> --model opus --effort high --prompt-file <file>` (run_in_background: true, "
        "--timeout 0). The plan is discussed and approved in the Planner's tab; you never read it. When it returns "
        f"`approved`, call ExitPlanMode with the one line \"{PLAN_APPROVED_LINE}\"; no second approval is asked. "
        f"{MODE_HINT}",
        "- Otherwise (CLAUDE_ORCHESTRATOR=off, or a quick read-only look before routing):",
    ]


def plan_mode_section(cli_path=None, planner=True):
    cli = shell_cli(cli_path or default_cli_path())
    return "\n".join([
        "Plan mode (inside Herdr):",
        *(planner_lines(cli) if planner else []),
        f"- Explore → `{cli} run explore --model <m> --prompt-file <file>`",
        f"- Plan → `{cli} run plan --delegate --model opus --prompt-file <file>`",
        "- Both roles are read-only (Edit, Write, NotebookEdit and the Agent tool are disabled) and are the plan-mode "
        "equivalents of the built-in Explore and Plan agents; running them does not violate plan mode. Write the plan "
        "file yourself from the result, then call ExitPlanMode.",
    ])


def herdr_section(cli_path=None, planner=True):
    cli = shell_cli(cli_path or default_cli_path())
    return "\n".join([
        "# Herdr sub-agents",
        "",
        f"herdr-agent CLI: `{cli}` (also `$HERDR_AGENT` in Bash; usage in the `herdr-agent` skill).",
        "",
        f"- Inside Herdr, run every sub-agent with `{cli} run <role> --model <m> --effort <e> --prompt-file <file>`, "
        "never the built-in Agent tool. Each agent gets its own tab that closes when it finishes; its stdout is the "
        "agent's final report. The Agent tool is blocked by a hook here.",
        "- Parallel agents: one Bash call per agent, each with `run_in_background: true`.",
        "- Never answer a sub-agent's permission or folder-trust dialog yourself (exit code 3); show it to the user "
        "and ask.",
        "- Before the first agent in a folder Claude Code has never opened, ask the user to run `claude` there once "
        "and accept the folder-trust dialog.",
        "",
        plan_mode_section(cli_path, planner),
    ])


def herdr_brief(cli_path=None):
    cli = shell_cli(cli_path or default_cli_path())
    return "\n".join([
        "# Herdr sub-agents",
        "",
        f"herdr-agent CLI: `{cli}` (also `$HERDR_AGENT` in Bash; usage in the `herdr-agent` skill). Inside Herdr "
        "every sub-agent runs through it; the built-in Agent tool is blocked by a hook.",
        "- Before the first agent in a folder Claude Code has never opened, ask the user to run `claude` there once "
        "and accept the folder-trust dialog.",
    ])


def fit_budget(text, skill_path=None, budget=CONTEXT_BUDGET):
    if len(text) <= budget:
        return text
    tail = f"\n\nFull rules: {skill_file(skill_path).resolve()}"
    limit = budget - len(tail)
    cut = 0
    for m in SECTION_RE.finditer(text):
        if m.start() > limit:
            break
        cut = m.start()
    head = text[:cut].rstrip() if cut else text[:limit].rstrip()
    return head + tail


def with_autonomy(text, kind, autonomy):
    from .autonomy import kind_rules
    rules = kind_rules(kind, autonomy)
    if not rules:
        return text
    return f"{text}\n\n{rules}" if text else rules


def build_context(env=None, cli_path=None, skill_path=None, autonomy=None):
    env = env if env is not None else os.environ
    cli_path = cli_path or default_cli_path()
    parts = []
    orchestrator = not core.env_off("CLAUDE_ORCHESTRATOR", env=env)
    body = orchestrator_body(cli_path, skill_path) if orchestrator else ""
    if body:
        parts.append(body)
    if core.in_herdr(env):
        parts.append(herdr_brief(cli_path) if body else herdr_section(cli_path, planner=orchestrator))
    return with_autonomy(fit_budget("\n\n".join(parts), skill_path), "", autonomy)


def child_lines(kind, cli):
    from . import policy
    children = policy.allowed_children(kind)
    if not children:
        return ["- You launch no sub-agents."]
    lines = [f"- You may launch only these kinds: {', '.join(children)}. Every launch: `{cli} run <role> "
             "--kind <kind> --model <m> --effort <e> --prompt-file <file>` (run_in_background: true, one Bash call "
             "per agent). Any other kind is refused with exit 2. The Agent tool is redirected to herdr-agent."]
    orchestrators = [k for k in children if policy.is_orchestrator(k)]
    if orchestrators:
        names = {v: k for k, v in policy.AGENT_KINDS.items()}
        lines.append("- Orchestrator children are interactive: launch them with `--agent herdr-agents:<name> --kind "
                     "<kind> --timeout 0` (" + ", ".join(f"{k} = {names[k]}" for k in orchestrators) + "); they "
                     "talk to the user in their own tab and return one JSON line {status, result_file, paths}. Do "
                     "not read their files unless your role needs them, and never re-ask the user what they asked.")
    lines.append("- Exit codes: 0 done, 2 refused, 3 a dialog needs the user, 4 timeout, 5 the agent died (its "
                 "children are closed), 7 API error after one automatic continue. Report 5 and 7 to the user.")
    return lines


def write_guard_line(kind):
    from . import policy
    if not policy.guards_bash(kind):
        return ("- Write guard: Edit and Write work only inside the artifacts directory; anything else is denied. "
                "Never write files through Bash. Code changes go to the agents you launch.")
    scope = ""
    if kind == policy.IMPLEMENTER:
        scope = (" As the Implementer you may Write only `prompts/` and `implementation-<n>.md` inside it; "
                 "other artifacts are read-only for you.")
    return ("- Write guard: Edit and Write work only inside the artifacts directory; anything else is denied." + scope +
            " Bash and Monitor may run only read-only commands, git read subcommands, test runners and the "
            "herdr-agent, agent-report and vault CLIs; redirects may go only to the artifacts directory, a temp "
            "directory or /dev/null; anything else is denied. Code changes go to the agents you launch.")


def kind_context(kind, env=None, cli=None, autonomy=None):
    from . import artifacts, policy
    if not policy.is_orchestrator(kind):
        return ""
    env = env if env is not None else os.environ
    cli = shell_cli(cli or default_cli_path())
    adir = env.get(artifacts.ENV_DIR) or ""
    statuses = policy.done_statuses(kind)
    checked = [s for s in statuses if artifacts.format_for(kind, s)]
    lines = [
        f"# herdr-agents: {kind} orchestrator",
        "",
        f"You are the `{kind}` orchestrator of the herdr-agents T1 flow, running interactively in your own Herdr "
        f"tab. herdr-agent CLI: `{cli}` (also `$HERDR_AGENT` in Bash).",
        "",
        f"- Artifacts directory: `{adir}`. Write every file you produce (results, prompt files for children) there; "
        "it survives your tab closing." if adir else
        "- Artifacts directory: not set (HERDR_ARTIFACTS_DIR is missing), so every Edit/Write is denied. Tell the "
        "user and never write files anywhere else.",
        write_guard_line(kind),
        *child_lines(kind, cli),
        "- A report with an `.html` page next to it: show the user the page's absolute path; pass the `.md` path to "
        "`done` and to other agents.",
        f"- A turn ending or a question to the user does not finish you. Finish only with `{cli} done --status "
        f"<{'|'.join(statuses)}> --result-file <absolute path> [--path name=<absolute path>]...`; the parent "
        "closes your tab after that. The result file must live in the artifacts directory, never in the agent dir.",
    ]
    if checked:
        lines.append(f"- For status {', '.join(checked)} the result file must follow the unified format: "
                     f"{TASKS_FORMAT}")
    return with_autonomy("\n".join(lines), kind, autonomy)
