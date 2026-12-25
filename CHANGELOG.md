# Changelog

## 0.8.0 - 2026-12-25

Integration stays 3.

- Markdown reports under `.agent-session/` get an HTML page next to them (`plan.md` → `plan.html`): light and dark theme,
  table of contents, highlighted code, phone layout, one offline file that works without JavaScript. Service files
  (`prompts/`, `mockups/`, briefs and prompts) get none.
- On the pages only `http`, `https`, `mailto`, relative and `#` addresses are links (others are plain text), local
  images show and remote ones are links, unused `[x]: …` lines stay visible and `Label: …` lines keep their own line.
- New PostToolUse hook `post-write` makes and updates the page on every Edit/Write; `done` adds missing and outdated
  pages. A plain skill install needs `herdr-agent setup` again for the hook.
- New command `herdr-agent render [--title T] [--project P] <file.md|dir>...`.
- `run`/`wait`/`send --wait` results of interactive agents gain `html_file` when the page is up to date.
- `HERDR_AGENTS_HTML=off` (in the `env` block of the Claude Code settings) turns the automatic pages off.
- Orchestrators show the user the `.html` path; agents still pass the `.md` path to each other.
- Vendored mistune 3.4.0 (BSD-3-Clause) in `herdragent/render/vendor/`; still no dependencies to install.
- Bash guard: `herdr-agent render` is denied to the guarded orchestrators, and `setup` can no longer be reached behind an
  empty variable.

## 0.7.1 - 2026-12-23

- `switch-profile`: an idle interactive agent whose turn was cut off by an API error (a usage limit, for example) now gets its own prompt (`SWITCH_PROMPTS["api_error"]`): continue the turn, ask the user again if an answer was pending, and `wait <id> --close` again for live sub-agents. Before, it got the `idle` prompt ("Do not continue on your own") and stopped for good. The `state` in `--json` stays `idle`; all other prompts are unchanged.

## 0.7.0 - 2026-12-22

Integration stays 3.

- The Implementer now decides from the real diff (`git status` and `git diff` of every changed repo, not the writers' reports) whether the run needs the Test Review and Verify. Both run by default and any doubt means run. Verify may be skipped only when every change is documentation, the project's own version number or another very small edit that cannot change what the solution does; program logic, dependencies, `scripts`, `exports`, configuration, CI, build files, database migrations, behaviour Markdown (`agents/`, `skills/`, `prompts/`), Verify's `fix-tasks-<n>.md` and unfinished tasks always need it. The Test Review may be skipped when the test edits do not change what is tested (recorded as `skipped (test edits do not change what is tested)`), and is skipped whenever Verify is.
- New Implementer status `done_no_verify`: all tasks finished, Verify not needed. Main tells the user and does not start Verify; if the Stop gate still reports the changes as unverified, main runs the skip command it prints. When an earlier Implementer run with another status has no Verify result `passed` or `declined` yet, main starts Verify instead, with both reports and any previous `verify-<n>.md`.
- `implementation-<n>.md` gains `## Verification` and a `Reason` line under `## Test review`.
- Verify: `SKIP` or `NOTHING` from `vloop begin` means that repo needs no loop; when no repo has one, Verify finishes with `passed` at once.

## 0.6.4 - 2026-12-21

- `switch-profile` no longer refuses a sub-agent folder that needs its own trust entry (`.mcp.json` or MCP pre-approval in `.claude/settings.local.json`) when a parent is trusted in the target profile: the real run writes the entry for exactly that folder into the profile's `.claude.json` (backup `.claude.json.herdr-agent.bak`, log `auto-trusted <cwd> (parent <parent> is trusted)`). `--check` writes nothing; the home folder does not count as a parent; `HERDR_AGENT_AUTO_TRUST=off` turns the write off; a failed write is the usual refusal (exit 8, `untrusted`). The JSON keys and exit codes are unchanged.
- The hints after a relaunch (the `resume` session context, the three switch prompts and the "Profile switch" section of the skill) now advise `herdr-agent wait <id> --close`, so a finished agent's tab is closed even though the profile switch ended the original `run`. The defaults of `wait` and `send --wait` are unchanged.

## 0.6.3 - 2026-12-20

Integration stays 3.

- `switch-profile` tree marker: `<state>/switching/<root session id>.json` (`root_session_id`, `target_config_dir`, `started_at`, `by_pid`, `by_pid_start`). It is valid while `by_pid` is alive with the same start time and it is younger than 3 hours; a corrupt file or another root's marker is ignored. The marker is written after the lock and the untrusted check (also when there is nothing to switch) and a refused run leaves none. New flags: `--hold-pid PID` (the marker belongs to that pid and is kept after the command ends, so a worker can hold it for its whole run), `--release` (only removes the root's marker, exit 0; `--config-dir` is optional with it), `--working-timeout S` (overrides `HERDR_AGENT_SWITCH_WORKING_S`). `--check` writes no marker. SIGTERM now runs the cleanup (agent and tree markers, `restore.lock`) and exits 143; an agent whose old claude was already told to exit and whose relaunch had not ended gets `switch_failed` (`switch-profile was interrupted during the relaunch`) before its marker is removed, so a parent's `wait` returns `dead` without closing its tree.
- `spawn`/`run` refuse while a valid tree marker names another profile than the caller's `CLAUDE_CONFIG_DIR`: exit 2, `a profile switch of this session tree is in progress (to <target>); ... run this command again after the relaunch prompt`. Agents already on the target profile still start children.
- `switch-profile` exit code for a refusal (untrusted cwd, `restore.lock` held) is now 8 (`EXIT_SWITCH_REFUSED`) instead of 3, which already means `blocked`. 0 and 1 are unchanged.
- `switch-profile --json` adds `live` (ids of agents still alive in Herdr after the run: switched, plus failed ones that are not dead, plus skipped ones that are not `not running`, `exited during the switch`, `closed during the switch` or `finished`). `failed` entries get `"fallback": "previous profile"` (the agent was put back on the old profile and is alive) or `"dead": true` (neither profile started); `switched` entries get `"prompt": "pending (blocked on a dialog)"` when the relaunch ended on a dialog.
- Relaunch outcomes: `blocked` keeps the new tab (a live claude on a dialog) and leaves the prompt pending. `error` closes the failed tab, restores the launch record and `claude_config_dir` from a snapshot taken before the retarget, refreshes the agent marker and relaunches once on the previous profile; if that fails too, `meta.json` gets `switch_failed` and the agent is reported dead.
- New `meta.json` fields written by the switch: `relaunched_at_ns`, `relaunch_kept_result_ns` (written by every relaunch that returns `running`/`blocked`: for a non-interactive agent relaunched without a prompt because it already held a fresh, uncollected result for its current prompt, that result's `written_at_ns`; otherwise `null`), `pending_switch_prompt` (`{text, at_ns}`, taken once under `meta.lock` by `take_meta_field`), `switch_failed` (`{error, at_ns, target_config_dir}`); `null` means absent.
- `wait` after a switch: `since` becomes the newest of `last_prompt_at_ns` and `relaunched_at_ns`, so no result written before the relaunch is returned as `done`, except the kept result (its `written_at_ns` equals `relaunch_kept_result_ns` and is newer than `last_prompt_at_ns`), which is delivered as the answer to the current prompt (any later prompt hides it again); background-task notes are reset; a pending switch prompt is sent once when the agent is `idle`/`done`; the transcript fallback ignores text older than the relaunch; an agent with `switch_failed` returns `dead` (exit 5) without closing its tree, with a hint to `claude --resume <session id>`, and orphan sweeps leave its children alone.
- Prompts: a non-interactive agent that has not finished always gets the `working` prompt; an agent that already finished is skipped (`finished`); herdr state `unknown` waits at most `HERDR_AGENT_SWITCH_UNKNOWN_S` (30 s); the `blocked` prompt tells the agent to run `herdr-agent wait <id>` again for live sub-agents.

## 0.6.2 - 2026-12-19

Integration stays 3.

- `switch-profile`: a relaunched agent that is idle because its last turn ended on a Claude Code API error (for example a rate limit; detected like `wait` does, from the transcript after `last_prompt_at_ns`) now gets the `working` prompt and continues its task instead of the idle "do not continue on your own" prompt. Agents without an API error get the same prompt as before.

## 0.6.1 - 2026-12-18

Integration stays 3.

- New `herdr-agent switch-profile --root <sid> --config-dir <dir> [--target-name <name>] [--check] [--json]` (run by claude-profiles' `/switch-profile` worker, not by agents): relaunches every live sub-agent of the root session's tree, deepest first, with `--resume <same session id>` under another Claude profile. `--config-dir ""` means the default profile: `CLAUDE_CONFIG_DIR` is removed from the launch record's env. Per agent: a working turn gets up to 30 s and a dialog up to 60 s to end; the launch record gets the new `claude_config_dir`, env and `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1`; the old `claude` (confirmed with `ps`) gets SIGTERM, a second SIGTERM after 15 s, and is never SIGKILLed (still alive after another 15 s: the agent is reported as failed and left running); only then the new tab starts. A relaunched agent that was working, blocked or idle gets a matching prompt; a finished one (fresh `done.json`, or a fresh `result.json` with no background tasks or queued notifications) gets none. The JSON always has `switched`, `skipped`, `failed` and `untrusted`. Exit codes: 0 fine (also with no agents), 1 some failed, 2 usage, 3 refused with nothing changed (a cwd not trusted in the target profile's `.claude.json`, or another switch or a Herdr restore holds `restore.lock`, which the command holds for its whole run). `--check` only validates and lists what would be switched. Timeouts: `HERDR_AGENT_SWITCH_WORKING_S`, `_BLOCKED_S`, `_TERM_S`, `_READY_S`, `_POLL_S`.
- Switch marker `<agent dir>/switching.json` (`target_config_dir`, `started_at`, `by_pid`): while it is younger than 10 minutes and its process is alive, the agent counts as alive. `wait` (both loops) does not return `dead`, `blocked` or an idle-grace result, does not close the tree, and sends no automatic continue or watchdog re-send; after the marker goes away its state is reset and the fresh `pane_id`/`claude_config_dir` are read from disk. `send`/`keys` do not mark the agent dead, orphan sweeps do not close it or its children, and `gc` keeps its directory (`--close-idle` skips it).
- `meta.json` merge: `wait`, `send` and `keys` no longer write back their whole in-memory copy of `meta.json`; they re-read it and update only their own keys, so a relaunch's `pane_id`, `tab_id` and `claude_config_dir` are not overwritten by a waiting parent.
- `trust.is_trusted(cwd, config_dir=...)` checks another profile's `.claude.json` (`""` = `~/.claude.json`): an entry with `hasTrustDialogAccepted: true` for the folder or any parent counts (`false` does not stop the walk); a folder whose own `.claude/settings.local.json` pre-approves MCP servers, or which has a `.mcp.json`, needs its own entry; a missing `.claude.json` counts as untrusted. Without `config_dir` the old rule is unchanged.
- Resume context: on SessionStart `resume`, a session with live child agents gets a `Live sub-agents of this session (...)` block in its additional context, so a relaunched orchestrator knows which agents to `wait` for again.
- Test fake `herdr`: `pane process-info` reports a claude pid that cannot exist unless a pane sets `claude_pid`, and `extra_foreground` adds processes before it.

## 0.6.0 - 2026-12-11

Integration stays 3.

- agent-worktree auto modes: when the root session's agent-worktree task has `autonomy: auto` or `full-auto` in its state file (read-only; root from `HERDR_ROOT_SESSION_ID`, then the hook payload's `session_id`, then `CLAUDE_CODE_SESSION_ID`), the SessionStart hook appends a `Task autonomy (<mode>)` block with the rules of the session's kind to every orchestrator and to the main session (for main after the context budget, so it is never cut). A missing, unknown, `finished` or unreadable state means `interactive`, and then the context is byte-for-byte unchanged.
- New PreToolUse hook `pre-ask` (`^AskUserQuestion$`, timeout 5) denies AskUserQuestion in auto modes to the kinds that may not ask: implementer, critic, test-strategy and test-review in both modes, design and verify in `full-auto`. Main, the allowed kinds, `interactive` and state read errors stay silent. Manual installs re-run `herdr-agent setup`. The gate is fail-open (an empty `HERDR_AGENT_KIND` or an unreadable state stays silent): a convenience, not a security boundary.
- Every orchestrator file gets a `## Task autonomy` section that defers to the block (planner: Critic, self-approval with `Approved by: planner (full-auto)` in `full-auto`; design: self-approved mockups in `full-auto`; verify: `vloop begin` without `--max-failed`, automatic browser QA consent, cheap in-scope minor fixes, UNVERIFIED accept at the cap in `full-auto`; implementer, critic, test-strategy, test-review, reproducer: defaults instead of questions; triage and research: ask only about an unclear task; review: unchanged), and a line that dialogs the agent-worktree hooks do not answer stay the user's. The orchestrator skill gets an `## Auto modes` section for main (the whole chain without questions, a **Needs you** summary at the end). In `interactive` every asking step is unchanged.
- Bash guard: `agent-report` is matched against the realpath of `<config>/plugins/{cache,marketplaces}/agent-report`, so `agent-report note` works when the `plugins` directory is a symlink.
- Prompt delivery: a turn counts as started only on a positive signal (a user entry or a queued prompt in the transcript after the prompt, or a newer result); herdr's `idle` and `done` both mean "ready for input" (`unknown` too after the submit delays), so a tab that shows `done` after its SessionStart hooks is no longer taken as busy and its lost prompt is re-sent. Every prompt sent is saved as `<agent dir>/last-prompt.md` (`meta.last_prompt_path`) and re-sends use it.
- Watchdog in an interactive `wait`: `HERDR_AGENT_PROMPT_WATCHDOG_S` (default `60`) seconds after a prompt, an agent ready for input with an empty box and no turn gets the last prompt re-sent once (`prompt was lost after start, re-sending`); if that does not start a turn either, the user is notified. A `blocked` agent is left alone.
- Main keeps a "Needs you" exit-3 line in auto modes: a dialog or folder-trust prompt in a child tab is never answered automatically, so main lists the waiting tab and `wait`s again.
- Submit diagnostics: when the agent's transcript cannot be found (e.g. `CLAUDE_CONFIG_DIR` passed via `--env`), a `[herdr-agent] <id>: transcript for session ... not found under <dir>` line is logged once per submit attempt.

## 0.5.3 - 2026-12-09

Integration stays 3.

- `wait` no longer closes a non-interactive worker while a background-task notification is still queued: the Stop hook writes `pending_messages` into `result.json` and `turns.jsonl`, and the wait loop waits for the next turn instead of returning the intermediate result.
- Settle window of 5 s before a result is accepted, only after background tasks, queued notifications or queue operations in the wait; a newer result or a new turn in the transcript rejects the result. Agents without background tasks return at once.
- Safety net: a `pending_messages` result is accepted when the transcript shows no new turn for 30 s (then without the settle window); if the agent is gone, a fresh result is re-read once and accepted.
- New env `HERDR_AGENT_RESULT_SETTLE_S` (default `5`); non-numeric, `nan` and `inf` values are ignored, negatives count as `0`.

## 0.5.2 - 2026-12-06

Integration stays 3.

- agent-worktree integration (read-only, no dependency on the plugin's code): when the root session has an active agent-worktree task (`${AGENT_WORKTREE_STATE_DIR:-${XDG_STATE_HOME:-~/.local/state}/agent-worktree}/sessions/<root_session_id>.json`), `run` and `spawn` start the child tab in the matching directory of the task worktree when the requested cwd is in the main checkout of an active repo (a subdirectory missing in the worktree falls back to the worktree root; `.agent-session` and git-ignored paths are never redirected). `meta.json` records `cwd_redirected_from`. Without a state file nothing changes.
- The artifacts base directory (`.agent-session/`) of a linked worktree is now the repository's main checkout, so plans, results and reviews survive removing the worktree.
- `list --json` rows gain `cwd` (realpath) and `root_session_id` from `meta.json` (`null` when unknown, and for corrupt rows).
- Bash guard: orchestrators may run the read-only `agent-worktree status|map|list` (`--json`, `--session`, `--path`, `--all`), bound to the realpath of the installed plugin in the Claude plugin cache (or `AGENT_WORKTREE_CLI`), not to a name suffix; `ensure`, `start`, `finish` and the other subcommands stay denied.
- Bash guard: a command that runs `agent-worktree` is denied when it sets a `PYTHON*`, `PYENV_*`, `AGENT_WORKTREE_*`, `LD_*` or `DYLD_*` variable in any form (prefix, `env`, `export`, `read`, `printf -v`, after `cd`, in a loop), so the CLI cannot be pointed at a self-authored `sitecustomize.py` or interpreter. Recognising the CLI through `AGENT_WORKTREE_CLI` uses only the hook process's environment.
- The `.agent-session` exemption of the worktree redirect applies only below the repository's main root, so a repo located under a `.agent-session` folder is still redirected.

## 0.5.1 - 2026-12-06

Integration stays 3.

- New Bash guard: orchestrator sessions (triage, research, planner, design, critic, implementer, test-strategy, test-review, review) can no longer change project files through Bash or Monitor. Allowed: read-only commands, git read subcommands, test runners and the herdr-agent, agent-report and vault CLIs; redirects only to the artifacts directory, a temp directory or `/dev/null`. Protected env names (`HERDR_*`, `CLAUDE_*`, `GIT_*`, `PATH`, ...) cannot be set. It fails closed on anything it cannot parse. Verify, Reproducer, writers and the other leaf kinds are not guarded. Opt out with `HERDR_AGENTS_BASH_GUARD=off`. The `pre-bash` matcher is now `^(Bash|Monitor)$`; manual installs re-run `herdr-agent setup`.
- The Implementer may Write only `prompts/` and `implementation-<n>.md` inside the artifacts directory.
- `review serve --out` outside the artifacts directory is now denied for guarded kinds.
- Bash guard: arithmetic contexts are closed to array subscripts that run code (`a[$(cmd)]`): `((`, `let`, `$((` and `$[` are denied, operands of `-eq -ne -lt -le -gt -ge` in `[[ ]]`/`test` must be plain integers or variables holding one, `${name:offset:length}` needs plain integer bounds, `${name[sub]}` a plain integer, `@` or `*`, and the indirect `${!name}` is denied (`${!prefix*}` and `${!a[@]}` stay allowed).
- Bash guard: `git` is denied when it would run in or point into the artifacts directory or a temp directory (payload `cwd`, an earlier `cd`, `-C`, `--git-dir`, `--work-tree`), so a self-authored repo config (e.g. `core.fsmonitor`) cannot run commands; a relative path that cannot be resolved is denied too. Only `CLAUDE_PROJECT_DIR` from the hook env is exempt from the temp-directory rule (for git, test runners and write targets); the payload `cwd` never is, so `cd /tmp/x` in one call cannot exempt git or a test run in the next.
- Bash guard: bare `herdr-agent` and `agent-report` are resolved through `PATH` from the hook env and pass only when the resolved realpath is the herdr-agent CLI or an agent-report CLI inside the Claude config `plugins/{cache,marketplaces}/agent-report` dir, the same anchor as an absolute path; a missing `PATH` does not fall back to the hook process `PATH`.

## 0.5.0 - 2026-12-05

Integration stays 3.

- New interactive orchestrator **Review** (kind `review`, agent `review-orchestrator`): serves a GitHub-PR-style code review page for the working-tree changes, waits for the user's Submit (verdict, score 1-5, inline comments) and routes on its own: `fixes_needed` (writes `fix-tasks-<n>.md`), `needs_plan`, `approved` or `cancelled`. It writes `review-<n>.md`, the server writes `review-<n>.json`. Started by main only on the user's request; main then starts the Implementer and Verify, or the Planner. Never edits code.
- New CLI `herdr-agent review serve|url|stop` (stdlib HTTP server, vanilla JS frontend, vendored highlight.js 11.12.0, `?fixture=1` demo mode). Phone access through Tailscale: `tailscale serve --bg --set-path /herdr-review/<token>` next to the Herdr web UI mapping (`HERDR_REVIEW_EXPOSE=auto|tailscale-serve|tailnet-ip|off`, `HERDR_REVIEW_TAILSCALE`, `HERDR_REVIEW_IDLE_TIMEOUT`). Token in the path, Host and Origin checks; no login inside the tailnet.
- `done --status fixes_needed` is format-checked for kind `review` too; `review` joined the auto-allowed subcommands (not in plan mode) and the `setup` permission rules.
- Fixed: a prompt that never reached a new agent's input box left the parent waiting forever (the Critic got an empty tab). `run`, `spawn` and `send` now re-send a lost prompt when the agent is idle, the box is empty and the transcript has no user entry (`HERDR_AGENT_RESEND_ATTEMPTS`, default 2, `0` disables); if it is still undelivered the status is `error`, exit 1, with a `send <id> --prompt-file` hint and the tab kept.

## 0.4.0 - 2026-12-04

Integration stays 3.

- New interactive orchestrator **Test Strategy** (kind `test-strategy`, agent `test-strategy-orchestrator`): started by the Planner after the draft plan and before the Critic, it proposes contract, integration or e2e test tasks only where the change crosses modules, writes `test-strategy-<n>.md` and finishes with `proposed` or `not_needed`.
- New interactive orchestrator **Test Review** (kind `test-review`, agent `test-review-orchestrator`): started by the Implementer after all tasks pass acceptance when tests were written, it statically checks that the tests verify the required behaviour, writes `test-review-<n>.md` and finishes with `passed` or `issues_found`; the Implementer loops review, fix, review up to 3 rounds, then asks the user.

## 0.3.0 - 2026-12-01

Integration stays 3.

- New interactive orchestrator **Reproducer** (kind `reproducer`, agent `reproducer-orchestrator`): reproduces a reported bug without fixing it, through `readonly` agents for code reading and `verifier` agents for the repro commands, and writes `reproduction/<slug>.md`. It finishes with `reproduced`, `not_reproduced` or `cannot_reproduce` (blocked: no environment, data or access).
- Main, the Planner, Research and the Implementer may start the Reproducer (`run reproduce --agent herdr-agents:reproducer-orchestrator --kind reproducer`); the orchestrator skill routes "reproduce this bug" requests to it, and the Planner, Research and Implementer definitions say when to start it and how to use its result.

## 0.2.2 - 2026-11-30

Integration stays 3.

- Fixed: on oh-my-zsh robbyrussell (`➜  dir git:(branch) ✗`) the shell prompt was not recognised and every spawn waited 30 s ("shell prompt not detected after 30s; starting anyway"). `looks_like_prompt` (used by `wait_shell_ready` and the restore `classify`) now also accepts lines starting with `➜`, `❯` or `λ` and `git:(` lines ending with `)` or `✗`. New env `HERDR_AGENT_PROMPT_RE`: an extra regex (`re.search` on the stripped line) for other prompt themes; an invalid regex is logged once and ignored.
- The orchestrator skill states that every `$HERDR_AGENT ...` Bash call is one command (one line or `\` continuations) with absolute literal paths, no `VAR=...` lines and no shell variables other than `$HERDR_AGENT`; otherwise the call is not auto-allowed and Claude Code asks the user.
- Docs: auto-trust entries for deleted folders stay in `~/.claude.json` and are harmless (no change to the trust code).

## 0.2.1 - 2026-11-29

Integration stays 3.

- Fixed: the SessionStart context was 15.6 KB, over Claude Code's 10,000-character cap, so the model saw only a 2,000-character preview without Routing or Plan mode. The orchestrator skill now has a compact core (routing, plan mode, starting agents, rules) followed by a `## Reference` section; only the core and a short Herdr section are injected (under 8,000 characters, Routing and Plan mode end before character 2,000), with the skill's absolute path for reading the Reference on demand. Oversized text is cut at a section boundary with a `Full rules: <path>` line.
- Fixed: a role launched without `--kind` (for example `herdr-agent run claude` from main) inferred kind `worker` and lost Edit/Write. It keeps its tools again, as in 0.1.2; only an explicit `--kind worker` disables them. The orchestrator skill starts ordinary sub-agents with `--kind worker`.
- Fixed: `gc` and `list` no longer treat agents of another Herdr session as gone. `spawn` records the Herdr socket (`herdr_socket`) and `root_session_id` in meta; `gc` keeps agents of a running foreign session and removes them only once that server is not running (`server_not_running`); old metas are removed only when no running session knows them; `--close-idle` and the orphan sweep touch only the current session. `list` shows the current session; `list --all` shows every session with a `session` column.
- Fixed: `done.json` was removed with the agent directory before tools such as agent-report could read it. `herdr-agent done` now also writes a durable done record (schema 1, same JSON as `done.json`) to `<artifacts_dir>/done/<agent_id>.json` and `<state_dir>/done/<root_session_id>/<agent_id>.json`; `gc --artifacts` prunes old index directories. Contract in `docs/DESIGN.md` section 14.
- The plan-approved result and the orchestrator skill tell main to suggest shift+tab when leaving plan mode did not bring back the user's earlier permission mode (for example auto).
- `MultiEdit` is no longer in any `--disallowedTools` list or agent definition: Claude Code has no such tool and warned "Deny rule MultiEdit matches no tool" in every orchestrator tab.

## 0.2.0 - 2026-11-28

Integration 3. Compat: agent-verify-loop >= 0.5.0 and agent-vault >= 0.3.1 use `--kind`; older versions keep working through the legacy kind.

- Agent kinds and an allow-list of who may launch whom (`policy.py`): orchestrator kinds `triage`, `research`, `planner`, `design`, `critic`, `implementer`, `verify`; leaf kinds `readonly`, `writer`, `worker`, `vault`, `verifier`; plus `legacy`. `run`/`spawn` take `--kind`; the kind is inferred from the role or `--agent` when omitted. A forbidden launch is refused with exit 2. `HERDR_AGENT_MAX_DEPTH` and `--delegate` still apply to `main`, `legacy` and `worker` parents. The keeper kind is named `vault`.
- `worker` agents lose `Edit,Write,NotebookEdit,MultiEdit`; `writer` keeps them. `HERDR_AGENTS_POLICY=legacy` restores the old worker tools.
- Interactive agents (`--interactive`): the parent waits for `herdr-agent done --status <s> --result-file <f> [--path name=file]`, which writes `done.json`; `blocked`/`idle` never end the wait. Exit 5 on a dead agent, 7 after one automatic `continue` on an API error.
- Focus and notifications (`--focus auto|always|never`): an interactive agent's tab is focused, focus returns to the parent when it closes, and a herdr notification fires when an unfocused agent is blocked or idle for 2 s. New `herdr.py` helpers `tab_focused`, `focus_tab`, `pane_tab`, `notify`; the fake herdr gained `tab focus` and `notification show`.
- Stable artifacts: `.agent-session/<root_sid>/<slug>/` (added to `.git/info/exclude`), `--task SLUG`, `--artifacts-dir`, env `HERDR_ARTIFACTS_DIR`, `herdr-agent artifacts`, and `docs/TASKS-FORMAT.md` with a heading check of `plan.md` and `fix-tasks-*.md` at `done`.
- Cascading close: ending an interactive agent closes its descendants (`close_tree`); `gc --orphans` closes agents whose parent is gone, `gc --artifacts` removes old session directories.
- Hooks: write guard R8 (`pre-write`) lets orchestrator kinds write only inside `HERDR_ARTIFACTS_DIR` and fails closed. It does not cover writes made through Bash. `pre-exit-plan` approves ExitPlanMode once from a fresh plan-approval marker; auto-allow of `done` and `artifacts`; the Agent-tool redirect decides by kind; `kind_context` is injected into orchestrator sessions; plan mode allows `planner` and `research` kinds.
- `herdr-agent setup` (manual install) registers the `pre-write` and `pre-exit-plan` hooks too, matching `hooks/hooks.json`; run `herdr-agent setup` again to upgrade an existing install. The pre-bash hook no longer auto-allows `gc --artifacts` (it deletes session directories) unless `--dry-run` is given. An interactive agent's `done` result honours `--json` (one JSON object with `id`, `status`, `result_file`, `paths`).
- Seven orchestrator agent definitions (`triage-researcher`, `research-orchestrator`, `planner-orchestrator`, `design-orchestrator`, `critic-orchestrator`, `implementer-orchestrator`, `verify-orchestrator`); the `orchestrator` skill routes main to them (old flow outside Herdr or with integration < 3); the `herdr-agent` skill documents kinds, `done`, focus and artifacts.
- `version --json` reports `integration: 3`.

## 0.1.2 - 2026-11-21

- Plan role and orchestrator planner prompts respect agent-vault project guardrails (`vault guardrails`); ADR or convention changes are flagged as proposals. The planner uses the command from the session's `Guardrails CLI:` line.
- Read-only agents (`explore`, `plan`, `--read-only`; tab env `HERDR_AGENT_READ_ONLY=1`) get an auto-allow for a single absolute-path agent-vault CLI call (`.../skills/vault/bin/vault`) with `guardrails`, `search`, `lessons`, `resolve`, `covering` or `status`.

## 0.1.1 - 2026-11-17

- Orchestrator skill: delegated agents record implementation decisions with `agent-report note` and end their final report with a `## Decisions` section.
- Integration 2: agent tabs get `HERDR_ROOT_SESSION_ID` and `HERDR_AGENT`, and forward `AGENT_VAULT_DIR`/`CLAUDE_VAULT_DIR`.
- Plan mode auto-allows `run vault-keeper` only with `--read-only`; the Agent-tool redirect adds it for `Operation: search`.
- The Agent-tool redirect of `vault-reviewer` (bare or plugin-namespaced) always adds `--read-only`, so plan mode auto-allows it.
- `setup`/`doctor` warn about a foreign SessionStart hook that injects orchestrator rules.

## 0.1.0

- `herdr-agent` skill and CLI: run Claude sub-agents as real interactive sessions in Herdr tabs (`run`, `spawn`, `wait`,
  `send`, `keys`, `result`, `screen`, `status`, `list`, `close`, `gc`, `path`, `version`); the final message comes back
  through a per-agent Stop hook file; exit codes for blocked, timeout, dead, no result and API errors.
- Read-only roles `explore` and `plan`, `--read-only`, `--agent NAME` for custom agents, `--delegate` for one level of
  read-only nested sub-agents.
- Plan mode through Herdr: the Agent tool is redirected to `herdr-agent run explore|plan`.
- `orchestrator` skill injected into every main session (opt out with `CLAUDE_ORCHESTRATOR=off`).
- Hooks: SessionStart (context injection, `$HERDR_AGENT` export, launch recording), SessionEnd (marks a session the user
  quit so restore skips it), PreToolUse Agent redirect, PreToolUse Bash
  auto-allow for `herdr-agent` commands (`keys` never allowed).
- Restore after a Herdr restart: bundled Herdr plugin relaunches agents and main sessions with their original flags and
  `CLAUDE_CONFIG_DIR`; `herdr-agent herdr status|startup`.
- `herdr-agent setup` (hooks, permission rules, bin link, Herdr plugin; `--scope`, `--only`, `--dry-run`, `--uninstall`) and
  `herdr-agent doctor`.
- Python shim that finds an interpreter ≥ 3.10.
- Claude Code plugin and marketplace manifests.
