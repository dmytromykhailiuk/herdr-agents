---
name: herdr-agent
description: Run Claude sub-agents as real interactive Claude sessions, each in its own Herdr tab that closes automatically when the agent finishes, with the result returned through a file (never scraped from the terminal). Inside Herdr this replaces the built-in Agent tool, including the Explore/Plan agents in plan mode (read-only roles explore and plan). Use when running inside Herdr, or when the user asks for sub-agents/delegation "in herdr", "in a separate tab" or "visible agents". Also runs the interactive specialized orchestrators (`--kind`, `--interactive`, `done`, `artifacts`). Requires HERDR_ENV=1.
---

# herdr-agent

CLI (below: `$HA`): use the absolute path given in the session context. It is also exported as `$HERDR_AGENT`
in Bash, and `herdr-agent path` prints it when `herdr-agent` is on PATH. Always call it by that absolute path.

Every agent gets a unique id `<role>-<6 hex>`, used as the Herdr agent name, the tab
label and its directory `$TMPDIR/herdr-agents/<id>/` (`meta.json`, `prompt.md`,
`result.md`, `turns.jsonl`). A Stop hook, installed only for that agent through a
per-agent `--settings` file, writes the final message atomically to `result.md`.
The directory is deleted after a successful run unless `--keep-files` is passed.
Interactive agents finish only through `done`, which writes `done.json` there (see Interactive agents).

Check `test "$HERDR_ENV" = 1` first. If it fails, say so and fall back to the Agent tool.

## Run one agent

```bash
$HA run <role> --model sonnet --prompt "<self-contained task>" [--timeout SEC] [-- <claude args>]
```

Stdout carries only the agent's final message. Status lines go to stderr. On
success the tab is closed and the files are removed.

`--json` output includes `session_id` (the agent's Claude session), and every agent tab gets
`HERDR_PARENT_SESSION_ID` (the spawning session's `CLAUDE_CODE_SESSION_ID`), `HERDR_ROOT_SESSION_ID` (the depth-0 root
session) and `HERDR_AGENT` (the CLI path). It also gets `HERDR_AGENT_KIND` (its kind), `HERDR_AGENT_PARENT_ID` (the
parent agent's id, empty under the main session), `HERDR_AGENT_INTERACTIVE` (`1` for interactive agents) and, for
orchestrators and their descendants, `HERDR_ARTIFACTS_DIR` (the task's artifacts directory).

- The Bash tool times out after 10 minutes, so run anything that may take longer
  with `run_in_background: true`. You are notified when it exits, and the output
  holds the result.
- Use `--prompt -` for stdin or `--prompt-file PATH` for long prompts.
- Use `--env KEY=VAL` (repeatable, also on `spawn`) to set extra environment variables in the agent's tab.
  `HERDR_*` keys are reserved and rejected.
- Use `--cwd DIR` for another directory.
- `--focus auto|always|never`: `auto` (the default for interactive agents) focuses the new tab only when the
  caller's tab is focused; non-interactive agents default to `never`. Use `always` only when the user wants to
  watch the agent.

## Roles, read-only agents and custom agents

`<role>` is a free label (`general`, `review`, `fix`, ...) except for two built-in read-only roles:

| role | what it is |
|---|---|
| `explore` | read-only research: Edit, Write, NotebookEdit, Agent, Task, EnterPlanMode and ExitPlanMode are disabled; it reports findings with paths and lines |
| `plan` | read-only like `explore`, and returns a step-by-step plan with critical files, trade-offs and risks, respecting the project's guardrails (needed ADR or convention changes are flagged as proposals) |

- `--read-only` applies the same read-only preset to any role.
- `--agent NAME` starts the agent as the Claude Code custom agent `NAME` (`claude --agent NAME`); the role
  defaults to `NAME`.
- Read-only agents still run in auto permission mode; they are not started in plan mode, because a sub-agent in
  plan mode would end its turn on an ExitPlanMode dialog.

## Kinds and the allow-list

Every agent has a kind. Who may launch whom is decided by the kind graph, not by a depth number:

| kind | what it is |
|---|---|
| `triage`, `research`, `planner`, `design`, `critic`, `implementer`, `verify`, `reproducer`, `test-strategy`, `test-review`, `review` | specialized orchestrators: interactive, never edit project files, write only inside `HERDR_ARTIFACTS_DIR` (a hook enforces it) |
| `readonly` | read-only research (the `explore`/`plan` roles, `--read-only`) |
| `writer` | edits project files; only the Implementer launches writers; writers delegate to nobody |
| `worker` | an ordinary agent (commands, lookups); with an explicit `--kind worker`, Edit, Write and NotebookEdit are disabled; without `--kind` it keeps them, as in 0.1.2 |
| `verifier` | verification agents (roles `verify-*`); the Reproducer runs its repro commands through them |
| `legacy` | an agent started with `--delegate` and no kind (the 0.1 behavior) |

Knowledge-base keeper agents get their own leaf kind automatically from their role or agent name.

| parent | may launch |
|---|---|
| main session | `worker`, `readonly`, `verifier`, `legacy`, `triage`, `research`, `planner`, `design`, `implementer`, `verify`, `reproducer`, `review`, keeper agents |
| `planner` | `research`, `design`, `critic`, `test-strategy`, `reproducer`, `readonly`, keeper agents |
| `research` | `readonly`, `reproducer`, keeper agents |
| `triage`, `design`, `critic` | `readonly`, keeper agents |
| `implementer` | `writer`, `reproducer`, `test-review` |
| `reproducer` | `readonly`, `verifier`, keeper agents |
| `test-strategy`, `test-review`, `review` | `readonly`, keeper agents |
| `verify` | `verifier`, keeper agents |
| `legacy` | `readonly` |
| leaf kinds | nobody |

- The kind comes from `--kind KIND`, else from `--agent herdr-agents:<name>` (for example
  `herdr-agents:planner-orchestrator` → `planner`, `herdr-agents:reproducer-orchestrator` → `reproducer`), else
  from the role (`explore`/`plan`/`--read-only` → `readonly`, `verify-*` → `verifier`), else `--delegate` →
  `legacy`, else `worker`.
- A launch outside the table is refused with exit 2 and a message that names the allowed kinds (for example
  "planner may not launch planner (allowed: …)"). `HERDR_*` keys in `--env` are refused, so a kind cannot be forged.
- `HERDR_AGENTS_POLICY=legacy` in the caller's environment gives `--kind worker` agents their edit tools back
  (emergency escape).

## Interactive agents

Orchestrator kinds are interactive automatically; `--interactive` makes any other agent interactive.

- The agent talks to the user directly in its tab (AskUserQuestion, new messages at any time). The end of a turn,
  a question or a dialog does not finish it, and none of them reaches the parent: `run`/`wait` stay silent and
  never return exit 3 for it.
- When the agent's tab is not focused and it waits for the user (a question, a dialog, or an idle turn without
  `done`), the user gets a Herdr notification.
- The agent finishes only with
  `$HA done --status STATUS --result-file ABS [--path NAME=ABS]...`. The status must be one of its kind's
  statuses, the result file must exist, be absolute and lie outside the herdr-agents state directory. For
  `planner`/`approved`, `verify`/`fixes_needed` and `review`/`fixes_needed` the file must follow the tasks format (`docs/TASKS-FORMAT.md`
  in the plugin); `done` lists the missing parts otherwise.
- The parent's `run` (or `wait`, `send --wait`) then prints exactly one JSON line
  `{"status": …, "result_file": …, "paths": {…}}` and never the file's contents, closes the agent's descendants and
  its tab, and returns focus to the parent's tab when the closed tab was focused. The line also has `html_file` when
  the result file has an up-to-date HTML page (see HTML pages).

| kind | `done` statuses |
|---|---|
| `triage` | `implement`, `plan` |
| `research`, `critic` | `done` |
| `planner` | `approved`, `rejected`, `cancelled` |
| `design` | `approved`, `cancelled` |
| `implementer` | `done`, `done_no_verify` (all tasks finished, Verify not needed), `needs_plan`, `failed` |
| `verify` | `passed`, `fixes_needed`, `declined` |
| `reproducer` | `reproduced`, `not_reproduced`, `cannot_reproduce` (blocked: no environment, data or access) |
| `test-strategy` | `proposed`, `not_needed` |
| `test-review` | `passed`, `issues_found` |
| `review` | `approved`, `fixes_needed`, `needs_plan`, `cancelled` |
| other interactive agents | `done` |

Run interactive agents with `run_in_background: true` and no timeout (`--timeout` defaults to 0): they wait for the
user and outlast the 10-minute Bash limit.

## Artifacts

Results of orchestrators live in a stable task directory that survives the tabs closing:
`<git toplevel or cwd>/.agent-session/<root session id>/<task slug>/`. `.agent-session/` is appended once to
`.git/info/exclude`, so nothing ends up in git and no tracked `.gitignore` changes.

- `--task SLUG` on `run`/`spawn` of an orchestrator selects the task directory; every orchestrator of one task
  gets the same slug. Descendants inherit `HERDR_ARTIFACTS_DIR` from their parent.
- `$HA artifacts [--task SLUG]` prints the directory (creating it when needed).
- Inside it: `triage.md`, `research/<slug>.md`, `plan.md`, `mockups/`, `critic-<n>.md`, `implementation-<n>.md`,
  `verify-<n>.md`, `review-<n>.md`, `review-<n>.json`, `fix-tasks-<n>.md`, `reproduction/<slug>.md`, `test-strategy-<n>.md`, `test-review-<n>.md`, `prompts/`.

## HTML pages

Markdown reports for the user get an HTML page with the same name next to them (`plan.md` → `plan.html`), made by the
plugin without a model. Never write these pages yourself. The `.md` stays the source: `done`, `result_file` and other
agents use it.

- Which files: `.md` under `.agent-session/<session>/`: directly there, in `<slug>/`, `<slug>/research/` and
  `<slug>/reproduction/`. Not `prompts/`, `mockups/`, other folders, dot-files, nor (outside `research/` and
  `reproduction/`) `brief.md`, `brief-*.md`, `prompt.md`, `prompt-*.md`, `*-prompt.md`.
- When: the `post-write` hook (PostToolUse on Edit, Write, MultiEdit) after every write; `done` adds the missing and
  outdated pages of the task directory.
- `herdr-agent render [--title T] [--project P] <file.md|dir>...` makes pages by hand and prints one path per page. A
  named file is rendered wherever it is; `--title`/`--project` take one file. Exit 1: a named file got no page. It is
  not auto-allowed, and the Bash guard denies it to the orchestrators it covers.
- A report over 512 KB gets no page, and an `.html` not made by herdr-agent is never overwritten.
- Show the user the `.html` path on its own line. On a phone, tap it in the Herdr web UI (over Tailscale); scripts are
  off there until "Run scripts", and the page reads and switches theme without them.
- Off: `HERDR_AGENTS_HTML=off` in the `env` block of the Claude Code settings (a shell variable does not reach agent
  tabs). It stops the hook, the pages made by `done` and `html_file`, not an explicit `render`.

## Plan mode

Inside Herdr the built-in Agent tool is replaced by herdr-agent, plan mode included (a hook blocks the Agent tool
and names the command to run instead). In plan mode the main session hands the plan to the Planner orchestrator,
whose writes are limited to the artifacts directory:

- Planner → `$HA run planner --agent herdr-agents:planner-orchestrator --kind planner --task <slug> --model opus --effort high --prompt-file <file>`
- When it returns `approved`, a hook allows the next ExitPlanMode once without a second dialog.

The read-only roles stay the plan-mode equivalents of the built-in agents and do not violate plan mode:

- Explore → `$HA run explore --model <m> --prompt-file <file>`
- Plan (old flow, no approval in a tab) → `$HA run plan --delegate --model opus --prompt-file <file>`; the main
  session writes the plan file itself from the result, then calls ExitPlanMode.

## Reproducer

The Reproducer orchestrator reproduces a reported bug without fixing it. Main, the Planner, Research and the
Implementer may start it (background, wait for `done`):
`$HA run reproduce --agent herdr-agents:reproducer-orchestrator --kind reproducer --model opus --effort medium --prompt-file <file>`.
It writes `reproduction/<slug>.md` (verdict, environment, steps, commands and output, expected vs actual) and
finishes with `reproduced`, `not_reproduced` or `cannot_reproduce`, passing the file as `--path reproduction=…`.

## Test Strategy and Test Review

Two read-only orchestrators handle tests. Neither is started by main.

- **Test Strategy** is started by the Planner at its discretion, after the draft `plan.md` and before the Critic
  (skipped for docs-only, config-only or single-module changes):
  `$HA run test-strategy --agent herdr-agents:test-strategy-orchestrator --kind test-strategy --model opus --effort medium --prompt-file <file>`.
  It proposes contract, integration or e2e test tasks only where the change crosses modules, writes
  `test-strategy-<n>.md` (tasks as `S<n>` blocks, which the Planner merges into `plan.md` as `T<n>`) and finishes
  with `proposed` (at least one test task) or `not_needed`, passing the file as `--path test_strategy=…`.
- **Test Review** is started by the Implementer after all tasks pass acceptance and before `implementation-<n>.md`,
  only when tests were added or modified and the edits change what is tested (not just a version string, a typo or
  formatting):
  `$HA run test-review --agent herdr-agents:test-review-orchestrator --kind test-review --model opus --effort medium --prompt-file <file>`.
  It checks statically (it runs nothing) that the tests verify the required behaviour, not just the written code,
  writes `test-review-<n>.md` (traceability, remarks marked blocking or non-blocking, verdict) and finishes with
  `passed` or `issues_found`, passing the file as `--path test_review=…`. The Implementer loops review, fix, review
  for at most 3 rounds, then asks the user.

The Implementer decides from the real diff whether the run needs the Test Review and Verify. Both run by default and
any doubt means run. When every change is documentation, the project's own version number or another very small edit
that cannot change what the solution does, it skips both and finishes with `done_no_verify`; main then does not start
Verify.

## Review

The Review orchestrator serves a GitHub-PR-style code review page for the working-tree changes. Main starts it only when
the user asks for a code review (never by itself after Verify):
`$HA run review --agent herdr-agents:review-orchestrator --kind review --model opus --effort medium --prompt-file <file>`.
It runs `$HA review serve --repo <abs> --out <dir>/review-<n>.json` in the background, prints the local and the
tailnet URL (the phone opens the latter through Tailscale), waits for the user's Submit and finishes with
`approved`, `fixes_needed` (`fix-tasks-<n>.md` as the result file), `needs_plan` or `cancelled`, passing
`--path review=…` and `--path review_json=…`. On `fixes_needed` main starts the Implementer with the
fix-tasks, then Verify (unless the Implementer returns `done_no_verify`); on `needs_plan` the Planner with `review-<n>.md`.

- `$HA review serve --repo ABS [--repo ABS]... [--base REF] --out ABS [--title T] [--expose auto|tailscale-serve|tailnet-ip|off] [--port N] [--no-open] [--idle-timeout S]`
  blocks until Submit; exit 0 `review: submitted`, 3 git error or `review: empty diff`, 4 `review: stopped <reason>`.
- `$HA review url --out ABS [--wait S]` prints the `url:` and `warning:` lines (exit 4: the server is gone).
- `$HA review stop --out ABS` stops the server and removes its Tailscale mapping.
- Never run `tailscale serve ... off` without `--set-path`, and never `tailscale serve reset`: that also removes the Herdr
  web UI mapping.

## Run agents in parallel

Make one Bash call per agent in the same message, each with
`run_in_background: true`. Each call is an independent `$HA run ...` with its own
unique id. Do not chain them with `&` inside one call; separate calls give
separate notifications and outputs.

## Exit codes and what to do

| code | status | action |
|---|---|---|
| 0 | done | use the stdout result (interactive agents: the JSON line from `done`) |
| 3 | blocked | the agent is waiting on a dialog (permission, folder trust). Show the user the snapshot from stderr and ask how to answer. Then `$HA keys <id> <keys>` (e.g. `enter`, `down enter`, `esc`, `2 enter`) and `$HA wait <id> --close`. Never returned for interactive agents: the user answers in their tab |
| 4 | timeout | still running. `$HA wait <id> --close` later |
| 5 | dead | the user closed the tab or Claude exited. Its descendants are closed too. Report it; the result is lost (an interactive agent can be restarted with the same `--task`, its artifacts are kept) |
| 6 | no_result | the agent went idle without a final message. `$HA screen <id>`, then decide |
| 7 | api_error | the turn ended on a Claude Code API error ("API Error: …", e.g. the computer slept or the connection dropped), not a result. If the session was still alive, the CLI already sent one automatic `continue`; exit 7 means that turn also ended on an API error or the continue could not be delivered (see stderr). The tab and files are kept. Resume with `$HA send <id> --prompt continue --wait --close` (or, if the tab is gone, `claude --resume <session id>` in the agent's cwd, prefixed with `CLAUDE_CONFIG_DIR=<dir>` when stderr shows one). Never treat it as the agent's answer |
| 1 | error/busy | read stderr. `busy` means the agent is mid-turn: wait before sending |
| 2 | usage | fix the command line. Also: `a profile switch of this session tree is in progress`: this tree is being moved to another Claude profile; you will be relaunched and get a prompt, run the command again after it |
| 130 | interrupted | the agent keeps running in its tab; resume with `$HA wait <id>` |

Never approve permission dialogs or folder-trust dialogs on your own judgment.
They are the user's decision. If the user wants fewer prompts, pass the
permissions up front with `-- --allowedTools ...` or
`-- --permission-mode acceptEdits`.

An untrusted cwd (never opened in Claude, with no trusted parent) is refused before
any tab opens: exit 3 with "cwd is not trusted". Once the trust dialog is accepted
inside an agent's tab, the session would go on without its flags (new session id, no
`--settings`, so no result capture). Ask the user to run `claude` in that folder once and
accept the dialog, then retry. Or use a trusted dir (the current project dir) and pass
absolute paths in the prompt.

## Multi-turn agents

```bash
$HA spawn <role> --prompt "..."          # prints the id, returns immediately
$HA wait <id>                            # result of the current turn (tab stays)
$HA send <id> --prompt "follow-up" --wait [--close]
$HA close <id>                           # closes the tab and removes the files
```

`send` refuses while the agent is working. That guard stops a queued prompt from
picking up the previous turn's answer.

## Other commands

`$HA list [--all]` (agents of this Herdr session plus live state; `--all` adds the agents of other Herdr sessions with a
`session` column), `$HA status <id>`, `$HA result <id>`,
`$HA screen <id>`, `$HA gc [--older-than H] [--dry-run]` (removes directories of
agents whose tabs are gone; an agent of another Herdr session is kept while that session runs; never closes live tabs
unless `--close-idle` is passed (this session only); `--orphans` closes live agents of this session whose parent agent is
gone; `--artifacts` removes session directories
(`.agent-session/<root session id>/`, with all their task directories) and done records older than `--older-than` hours),
`$HA path` (the CLI's absolute path), `$HA version [--json]` (`integration` 3 or later has kinds, interactive agents
and artifacts).
`$HA close <id>` also closes the agent's descendants, deepest first.

## Profile switch

`herdr-agent switch-profile --root <sid> --config-dir <dir> [--target-name <name>] [--check] [--json]` is run by
claude-profiles' `/switch-profile` worker, never by an agent. It relaunches every live agent of the root session's tree,
deepest first, on another Claude profile with the same session id (exit 0 fine, 1 some failed, 2 usage, 8 refused:
an untrusted cwd in the target profile or another switch running; 3 is `blocked` elsewhere and not used here).
A cwd is untrusted when the target profile has no trust for it: no entry for it or a parent, or, for a folder with its
own `.mcp.json` or MCP pre-approval, no entry of its own and no trusted parent to inherit from (the home folder does not
count; `HERDR_AGENT_AUTO_TRUST=off` disables inheriting; a failed write also counts). With a trusted parent the switch
writes the folder's entry itself; `--check` writes nothing.
Flags beyond the above: `--hold-pid PID` (the tree marker belongs to that pid and stays after the command ends),
`--release` (only removes the root's tree marker; `--config-dir` is then optional), `--working-timeout S`.
While the command runs, `<state>/switching/<root sid>.json` is the tree marker (valid while its pid is alive with the
same start time and it is under 3 hours old): `$HA run`/`spawn` from a session still on another profile exit 2
(`a profile switch of this session tree is in progress`); run it again after the relaunch prompt.
If you were relaunched this way you get one prompt saying so: follow it, and run `$HA wait <id> --close` again in the
background for the live sub-agents listed in your session context. While an agent is being switched
(`<agent dir>/switching.json`), `wait` keeps waiting instead of returning exit 5.

`--json` has `switched`, `skipped`, `failed`, `untrusted` and `live` (agents still alive after the run). A `failed`
entry with `"fallback": "previous profile"` is alive on the old profile; with `"dead": true` neither profile started
and `meta.json` has `switch_failed`, so a parent's `wait` returns exit 5 without closing the tree (resume by hand with
`claude --resume <session id>`). A `switched` entry with `"prompt": "pending (blocked on a dialog)"` was relaunched onto
a dialog: its tab is kept and the prompt (`pending_switch_prompt` in `meta.json`) is sent once by the next `wait` when
the agent is idle. `wait` also never returns a result written before `relaunched_at_ns`, except the kept result: `relaunch_kept_result_ns` in `meta.json` (set by every relaunch that returns `running`/`blocked`) is the `written_at_ns` of the fresh uncollected result a non-interactive agent already held for its current prompt when it was relaunched without a prompt, otherwise `null`; that result is returned as the answer to the current prompt, and a later prompt hides it again. On a relaunch error the agent is
relaunched once on its previous profile before it is reported. A SIGTERM to `switch-profile` (exit 143) after it told
an agent's old claude to exit and before that agent's relaunch ended also gives that agent `switch_failed`, so its
parent's `wait` treats it the same way.

## Writing the prompt

The agent sees nothing from this conversation. Give it the goal, absolute paths,
constraints, and the shape of the answer you want back. Its system prompt already
tells it that its final message is the deliverable (interactive agents: that it finishes
with `done` and a result file). For large outputs, ask for a concise summary plus file
paths, not a dump of everything.

## Model and effort

| task | model | effort |
|---|---|---|
| run a script or command, simple lookup | haiku | medium |
| well-defined work with little unpredictability (spec'd edit, known fix, tests to a spec) | sonnet | medium |
| needs thinking or investigation (debugging, exploring code, planning, review, design within known bounds) | opus | medium |
| very ambiguous or complex, needs thinking outside the frame | opus | high |

- Without `--model` the agent uses the user's default model. `--effort` defaults to `medium`.
- Escalation: when a debug or investigation task comes back weak at `medium` (no root cause, a shallow or
  contradictory answer, obvious leads left unchecked), run it again at `high` with a new prompt that includes
  what the `medium` run found and where it fell short. Do not use `high` for other kinds of tasks.

## Permissions and depth

- Every agent tab opens in **auto mode** (`--permission-mode auto` is added by the CLI). Override with
  `--permission-mode <mode>`, with `--permission-mode ''` for Claude's own default, or by passing
  `--permission-mode` / `--dangerously-skip-permissions` after `--`, which takes precedence.
  Dialogs that still appear remain the user's decision (see above).
- Narrow tools and MCP for focused agents: `-- --allowedTools Read Grep Glob --strict-mcp-config`.
  `--disallowedTools` after `--` is merged with the role's disabled tools.
- Kinds: the allow-list above decides who may launch whom; the graph itself bounds the nesting (at most main →
  planner → research → readonly).
- Depth limit for `legacy` and `worker` agents: `HERDR_AGENT_MAX_DEPTH`, default 2. A sub-agent without a kind may
  spawn its own sub-agents only when its parent started it with `--delegate`. Use that only for broad read-only
  work (planning, research, investigation). Its sub-agents run one level deeper, cannot delegate further, and must
  not edit project files. Without `--delegate`, a sub-agent's spawn attempt is refused.
- Options are matched by their full names only; abbreviations are refused.
- The herdr-agents plugin auto-allows `$HA` commands (except `keys`) without a permission prompt, including `done`
  and `artifacts`; in plan mode only the read-only roles, the Planner and Research orchestrators and read-only
  subcommands are auto-allowed, with full option names and no extra claude args after `--`.

## Task autonomy (agent-worktree auto modes)

An agent-worktree task can start in `auto` or `full-auto` mode (`/agent-worktree:start-task auto|full-auto ...`;
see the agent-worktree plugin's README for the mode itself, its stop list and its permission hooks). herdr-agents
only reads the `autonomy` field of the task's state file for the root session (`HERDR_ROOT_SESSION_ID`, then the
hook payload's `session_id`, then `CLAUDE_CODE_SESSION_ID`); a missing, unknown, `finished` or unreadable state
means `interactive`, and then nothing below happens.

- **Context.** The SessionStart hook appends a block that starts with `Task autonomy (<mode>)` to the context of
  every orchestrator and of the main session: the rules of that kind (who may still ask, what to decide instead,
  the default for exit 3). For the main session it is added after the context budget, so it is never cut.
  Each orchestrator file has a `## Task autonomy` section that defers to this block.
- **Who may ask.** `auto`: triage, research, reproducer, planner (also the plan approval), design (mockup
  approval), verify (escalation after the attempt cap), review and main. `full-auto`: triage, research,
  reproducer, planner, review and main. For the other kinds the `pre-ask` PreToolUse hook (`^AskUserQuestion$`)
  denies AskUserQuestion with `auto mode: decide yourself (see the Task autonomy block for the default) and record
  it with agent-report note decision`. It stays silent for main, the allowed kinds, `interactive` and read errors.
- **Plan approval.** In `full-auto` the Planner approves its own plan (`Approved by: planner (full-auto)` as the
  first line of `## Context`) and Design its own mockups; in `auto` the user still approves both.
- **Exit 3** in a kind that may not ask: say which tab waits for the user, list it under Needs you and `wait` again.
- **agent-report guard.** The Bash guard accepts `agent-report` when its realpath lies under the realpath of
  `<config>/plugins/cache/agent-report` or `<config>/plugins/marketplaces/agent-report`, so a `plugins` directory
  that is a symlink no longer blocks `agent-report note decision` from orchestrators.

## Restore after a Herdr restart

Agents and main Claude sessions started with extra flags or a `CLAUDE_CONFIG_DIR` are recorded at launch. After a
Herdr server restart, the bundled Herdr plugin relaunches them with their original flags and env.
`$HA herdr status` lists the records and how each one currently matches a pane. Relaunched agents keep their kind
and artifacts directory. A background `run` in the main session dies with the restart; an interactive agent's
`done.json` stays in its directory, so `$HA wait <id> --close` picks up a result written in the meantime.

## Setup and diagnostics

As a Claude Code plugin, the hooks come with the plugin. For a plain skill install, `$HA setup` installs the
hooks, permission rules and the Herdr restore plugin (`--only hook,perms,bin,herdr`, `--dry-run`,
`--uninstall`). `$HA doctor` checks Python, Herdr, hooks, permissions and the restore plugin.

## Edge cases already handled by the CLI

- Id collisions between concurrent spawns (atomic `mkdir` plus a live-name check).
- Stale `blocked` state just after a dialog is answered (2 s debounce, and `keys` waits for the state to clear).
- A turn that ends with background tasks still running or with queued task notifications (keeps waiting for the final turn).
- A Stop hook that never fires (falls back to the session transcript, under `CLAUDE_CONFIG_DIR` when set).
- A turn that ends on a Claude Code API error: not reported as done; one automatic `continue`, otherwise exit 7.
- A pane moved to another tab (follows it by agent name). A tab the user split (closes only the agent's pane).
- Closing twice (idempotent). An untrusted cwd (refused up front).
- A shell still sourcing its profile when several tabs start at once: the CLI waits for an idle prompt before
  starting Claude, and a watchdog presses Enter for its own command if it still sits at the prompt.
- A prompt typed into Claude's input box but never submitted: the CLI presses Enter, up to 3 times, never on a
  dialog.
- A prompt that never reached the input box (agent idle, box empty, no user entry in the transcript): `run`, `spawn` and
  `send` re-send it (`HERDR_AGENT_RESEND_ATTEMPTS`, default 2, `0` disables). If it is still undelivered the status is
  `error` (exit 1) with the hint to run `$HA send <id> --prompt-file <file>` (`<agent dir>/prompt.md`, or
  `undelivered-prompt.md` for a lost `send` prompt) and the tab is kept: re-send it, never start the agent again.
- Turn start is confirmed only by a positive signal: a user entry (not meta) or a queued prompt in the transcript
  after the prompt, or a newer result. herdr's `idle` and `done` both mean "ready for input" (`unknown` too once
  the submit delays run out); any other status only means waiting. Every prompt sent (`spawn`, `send`, the
  automatic `continue`) is saved as `<agent dir>/last-prompt.md`, and re-sends use that last prompt.
- A prompt lost after the start (an interactive agent ready for input, an empty box and no signal
  `HERDR_AGENT_PROMPT_WATCHDOG_S` seconds after the prompt, default 60): `wait` re-sends the last prompt once
  (`prompt was lost after start, re-sending`) and notifies the user when that does not start a turn either. A
  `blocked` agent is left alone.
