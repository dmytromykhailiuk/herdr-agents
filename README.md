# herdr-agents

A Claude Code plugin that runs Claude sub-agents as real interactive sessions in [Herdr](https://herdr.dev) tabs. Each
agent gets its own tab that you can watch (or ignore); the tab closes when the agent finishes, and the agent's final
message comes back through a file, never by scraping the terminal.

| Piece | What it does |
|---|---|
| `herdr-agent` skill + CLI | `run`, `spawn`, `wait`, `send`, `keys`, `close`, `list`, … : one Claude session per Herdr tab, result captured by a per-agent Stop hook. Python 3.10+, stdlib only. |
| `orchestrator` skill | Orchestrator mode: the main session delegates all task work and keeps its own context small. Injected into every main session at start; opt out with `CLAUDE_ORCHESTRATOR=off`. |
| SessionStart hook | Injects the orchestrator rules and the Herdr rules (CLI path, plan-mode commands), exports `$HERDR_AGENT`, records the launch for restore. |
| SessionEnd hook | Marks a recorded main session as ended when the user quits it (`/exit`, Ctrl-D, logout), so restore does not reopen it. |
| PreToolUse hooks | Inside Herdr, blocks the built-in Agent tool and names the `herdr-agent` command to run instead (plan-mode Explore/Plan included); auto-allows `herdr-agent` Bash commands; in orchestrator sessions, denies Bash and Monitor commands that could change project files (Bash guard). |
| PostToolUse hook | Writes an HTML page next to every Markdown report under `.agent-session/` (see HTML reports). |
| Herdr plugin | After a Herdr restart, relaunches agents and main sessions that were started with extra flags or behaviour env (`CLAUDE_CONFIG_DIR`, `CLAUDE_ORCHESTRATOR`, `HERDR_AGENTS_*`, ...), with their original flags and env. |

## Requirements

- [Herdr](https://herdr.dev) ≥ 0.9.2 with its Claude integration (`herdr integration install claude`).
- Python ≥ 3.10. The `bin/herdr-agent` shim finds one itself (`python3.14` … `python3.10` on `PATH`, Homebrew, pyenv shims);
  set `HERDR_AGENTS_PYTHON` to force an interpreter.
- Claude Code.

Run the CLI inside Herdr (`HERDR_ENV=1`). Outside Herdr sub-agents go through the Agent tool as usual and the hooks do not
redirect them.

## Install

### Claude Code plugin

```
/plugin marketplace add dmytromykhailiuk/herdr-agents
/plugin install herdr-agents@herdr-agents
```

This installs the skills and the hooks. The Herdr restore plugin is a separate, global registration in Herdr, so install it once:

```
herdr-agent setup --only herdr
```

`herdr-agent` is not on `PATH` after a plugin install. Get its absolute path from:

- the session context: the SessionStart hook prints `herdr-agent CLI: '<path>'` at the start of every session;
- `$HERDR_AGENT` in any Bash call inside a Claude session in Herdr (`echo "$HERDR_AGENT"`);
- `herdr-agent path`, once the CLI is on `PATH`.

The simplest way: inside Herdr, ask Claude to run `"$HERDR_AGENT" setup --only herdr`.

The path points into the plugin cache (`~/.claude/plugins/cache/…/skills/herdr-agent/bin/herdr-agent`), so after a plugin update
rerun `setup --only herdr` with the new path. `setup --only herdr,bin` also links the CLI to `~/.local/bin/herdr-agent`
(`$HERDR_AGENT_BIN_DIR` overrides the directory) so `herdr-agent` works from any shell.

### Without the plugin system

```
git clone https://github.com/dmytromykhailiuk/herdr-agents
cd herdr-agents
skills/herdr-agent/bin/herdr-agent setup
```

`setup` writes the hooks and permission rules into `~/.claude/settings.json` and installs the Herdr restore plugin. Link the
two skills (`skills/herdr-agent`, `skills/orchestrator`) into `~/.claude/skills/` to get the skill texts. Add `--only
hook,perms,bin,herdr` to pick parts.

### `herdr-agent setup`

```
herdr-agent setup [--scope user|project] [--only hook,perms,bin,herdr] [--dry-run] [--uninstall] [--force]
```

| Part | What it installs |
|---|---|
| `hook` | SessionStart, SessionEnd and PreToolUse (`Agent\|Task`, `Bash\|Monitor`) hooks in `settings.json`. Skipped when the CLI runs from an installed plugin (the plugin provides them); `--force` installs them anyway. |
| `perms` | `Bash(<cli> run\|spawn\|wait\|send\|status\|result\|list\|screen\|review *)` allow rules for the CLI path (and its realpath, and the bin link). |
| `bin` | Symlink `~/.local/bin/herdr-agent` → the CLI. Not part of the default parts. |
| `herdr` | Copies `herdr-plugin/` to `~/.local/share/herdr-agents/herdr-plugin`, links it with `herdr plugin link`, writes the CLI pointer (`cli.json` in the state dir) and sets `resume_agents_on_restore = true` in Herdr's `config.toml` when it is not set. |

Default parts: `hook,perms,herdr`. `--scope project` writes `<repo>/.claude/settings.json` and supports only `hook` and `perms`.
Setup is idempotent, keeps every other key in `settings.json` and saves a `settings.json.bak` before the first change.
`--dry-run` prints what would change.

## Use

Call the CLI by its absolute path (below: `$HA`, which is `$HERDR_AGENT` in Bash).

```
$HA run <role> --model sonnet --prompt "<self-contained task>" [--timeout SEC] [-- <claude args>]
```

`run` opens a tab, sends the prompt, waits, prints the agent's final message on stdout (status lines go to stderr), then
closes the tab and removes the agent's files. Run anything long with `run_in_background: true`; for parallel agents make one
background Bash call per agent.

| Command | What it does |
|---|---|
| `run <role>` | spawn, wait, print the result, close the tab |
| `spawn <role>` | spawn, send the prompt, print the id and return |
| `wait <id> [--close]` | wait for the current turn and print its result |
| `send <id> --prompt … [--wait] [--close]` | follow-up prompt to a live agent (refused while it is working); a prompt lost on the way is re-sent, see `HERDR_AGENT_RESEND_ATTEMPTS` |
| `keys <id> <keys…>` | answer a dialog (`enter`, `down enter`, `esc`, `1`) and wait until unblocked |
| `result <id>` / `screen <id> [--lines N]` / `status <id>` | latest result / terminal snapshot / meta and live state as JSON |
| `review serve\|url\|stop` | the code-review page served from the working tree (Review orchestrator, see below) |
| `list [--json] [--all]` | agents of the current Herdr session with live state; `--all` adds other sessions' agents |
| `close <id> [--keep-files] [--force]` | close the tab and remove the files |
| `gc [--older-than H] [--close-idle] [--dry-run]` | remove directories of agents whose tabs are gone; agents of another running Herdr session are kept |
| `path`, `version [--json]` | the CLI's absolute path; version and integration number (currently 2) |
| `setup`, `doctor`, `hook …`, `herdr …` | installation, diagnostics, hook and Herdr-plugin entry points |

Options of `run`/`spawn`:

| Option | Meaning |
|---|---|
| `<role>` | Free label, becomes the id `<role>-<6 hex>` (Herdr agent name, tab label, directory `$TMPDIR/herdr-agents/<id>/`). `explore` and `plan` are read-only roles. Defaults to `--agent NAME`. |
| `--prompt TEXT` / `--prompt -` / `--prompt-file PATH` | The task. The agent sees nothing else from your conversation. |
| `--model M`, `--effort low\|medium\|high\|xhigh\|max` | Model alias/id and reasoning effort (default `medium`). |
| `--read-only` | Read-only preset for any role: Edit, Write, NotebookEdit, Agent, Task, EnterPlanMode and ExitPlanMode are disabled. |
| `--agent NAME` | Start the agent as the Claude Code custom agent `NAME` (`claude --agent NAME`). |
| `--delegate` | Let the agent spawn its own read-only sub-agents, one level deeper. |
| `--permission-mode M` | Default `auto`; `''` keeps Claude's own default. A `--permission-mode` after `--` wins. |
| `--cwd DIR`, `--workspace W`, `--focus` | Working directory, Herdr workspace, switch to the new tab. |
| `--env KEY=VAL` | Extra env for the agent's tab (repeatable). `HERDR_*` keys are reserved. |
| `--timeout SEC` | `run` only; `0` = no limit. `--keep` leaves the tab open after success. |
| `--json`, `--keep-files` | One JSON document (includes `session_id`); keep the agent directory. |
| `-- <claude args>` | Anything after a bare `--` goes to `claude`, e.g. `-- --allowedTools Read Grep`. |

### Exit codes

| Code | Status | Meaning |
|---|---|---|
| 0 | done | result on stdout |
| 1 | error / busy | read stderr; busy means the agent is mid-turn |
| 2 | usage | fix the command line |
| 3 | blocked | the agent waits on a dialog (permission, folder trust) or the cwd is not trusted; answer with `keys`, then `wait <id> --close` |
| 4 | timeout | still running; `wait <id> --close` later |
| 5 | dead | the tab was closed or Claude exited; the result is lost |
| 6 | no_result | the agent went idle without a final message; look at `screen <id>` |
| 7 | api_error | the turn ended on a Claude Code API error; the CLI already sent one automatic `continue`; tab and files are kept; resume with `send <id> --prompt continue --wait --close` |
| 130 | interrupted | the agent keeps running in its tab; `wait <id>` resumes |

Never approve an agent's permission or folder-trust dialog on your own judgment: show it to the user. An untrusted cwd (never
opened in Claude, no trusted parent) is refused before any tab opens: run `claude` there once and accept the dialog.
A nested git repo (or a linked worktree of one) inside a trusted folder, which Claude Code would ask about again, is
trusted automatically: herdr-agent sets `hasTrustDialogAccepted` for that one project in `.claude.json` (atomic write,
first-time backup `.claude.json.herdr-agent.bak`) and logs `auto-trusted <repo>`.
It also copies the parent's `.mcp.json` approvals (`enableAllProjectMcpServers`, `enabledMcpjsonServers`,
`disabledMcpjsonServers` from its `.claude/settings.local.json`, `.claude/settings.json` and legacy `.claude.json` entry) into the
repo's `.claude/settings.local.json`, where Claude Code's "New MCP server found" dialog stores its answer: lists are merged, an
explicit value already in the repo is kept, and it logs `inherited MCP approvals for <repo> from <parent>`. That file is personal and
conventionally git-ignored; add `.claude/settings.local.json` to the repo's `.gitignore`. `HERDR_AGENT_AUTO_TRUST=off` disables both.
Entries for deleted folders stay in `~/.claude.json`; they are harmless.

### Plan mode

Inside Herdr the built-in Explore and Plan agents are replaced by read-only `herdr-agent` roles, so plan mode works with
visible tabs:

- Explore → `$HA run explore --model haiku --prompt-file <file>`
- Plan → `$HA run plan --delegate --model opus --prompt-file <file>`

When Claude calls the Agent tool in plan mode, the PreToolUse hook denies it and puts the ready-made command (prompt written to
a file) in the deny reason. Both roles disable the editing tools, so they do not violate plan mode. The main session writes the
plan file from the result and calls ExitPlanMode. Read-only sub-agents run in `auto` permission mode, not in plan mode (a
sub-agent in plan mode would end on an ExitPlanMode dialog).

### Depth and delegation

An agent may spawn its own sub-agents only when its parent started it with `--delegate`; those run one level deeper and cannot
delegate further (`HERDR_AGENT_MAX_DEPTH`, default 2). Without `--delegate`, a spawn attempt from a sub-agent is refused.

## Orchestrator mode

Every main Claude session gets the `orchestrator` skill text injected at start: the main agent never does task work itself (no
code reading, edits, investigation, review, QA or commands). It splits the work, picks model and effort per subtask, delegates
through `herdr-agent` inside Herdr (the Agent tool outside it) and passes only condensed results along.

**Opt out:** set `CLAUDE_ORCHESTRATOR=off` (`0`, `false`, `no`) in the environment, e.g. in the `env` block of
`settings.json`, to stop the injection. Saying "do it yourself" lifts the rules for that one request. Sub-agents never receive
the orchestrator text; `/orchestrator` loads the skill by hand. Set `HERDR_AGENTS=off` to switch off all herdr-agents hooks.

## HTML reports

Agents keep writing Markdown; a Python script (no model) puts an HTML page with the same name next to it (`plan.md` →
`plan.html`). The page is one offline file with a light and dark theme, a table of contents, highlighted code and a
layout for phones; its labels are in Ukrainian.

- **Which files.** Reports under `.agent-session/<session>/`: `.md` files directly there, in `<slug>/`,
  `<slug>/research/` and `<slug>/reproduction/`. Service files get none: `prompts/`, `mockups/`, other folders,
  dot-files and, outside `research/` and `reproduction/`, `brief.md`, `brief-*.md`, `prompt.md`, `prompt-*.md`,
  `*-prompt.md`.
- **When.** The `post-write` hook (PostToolUse on `Edit`, `Write`, `MultiEdit`) after every write, in any session with
  the plugin; `done` adds the pages that are missing or outdated (for files written another way).
- **Result.** `run`, `wait` and `send --wait` add `html_file` to an interactive agent's JSON when the result file has
  an up-to-date page. `result_file` stays the `.md`.
- **By hand.** `herdr-agent render [--title T] [--project P] <file.md|dir>...` prints the absolute path of each page it
  made. A named file is rendered wherever it is; for a directory only its missing or outdated pages are. Exit codes: 0
  done, 1 a named file got no page, 2 usage.
- **Links and images.** Only `http`, `https`, `mailto`, relative and `#` addresses are links; any other link or image
  shows its text and address as plain text. Local images are displayed, remote ones are links.
- **Line breaks.** Wrapped lines of a paragraph are joined; a line that starts with a label (`Retro: …`) stays on its own.
- **Phone.** Tap the `.html` path in the Herdr web UI (over Tailscale). The web UI keeps scripts off until you press
  "Run scripts"; content, highlighting, contents and the theme switch work without them, but the chosen theme is not
  remembered there.
- **Limits.** Reports over 512 KB get no page; an `.html` not made by herdr-agent is never overwritten; footnotes,
  `[!NOTE]` blocks and bare `www.` links are not supported; toml, ini, css and scss code is not coloured. The CSS needs
  Safari 17.5 or later.
- **Off.** Set `HERDR_AGENTS_HTML=off` in the `env` block of the Claude Code `settings.json`: a variable exported in
  your shell does not reach agent tabs. It does not affect `render`.

The Markdown parser is [mistune](https://github.com/lepture/mistune) 3.4.0 (BSD-3-Clause), vendored with small patches in
`skills/herdr-agent/lib/herdragent/render/vendor/` (see `VERSION` there); nothing is installed.

## Restore after a Herdr restart

What Herdr does natively (≥ 0.9.2, `resume_agents_on_restore`, default on): it relaunches `claude --resume <session>` in the
panes that held a Claude session. What it does not do is reproduce the original flags and env, so an agent would come back
without `--settings` (no result capture), `--agent`, `--model`, tools or its `CLAUDE_CONFIG_DIR` profile.

The bundled Herdr plugin (`herdr-plugin/`, a `[[startup]]` hook running `herdr-agent herdr startup`) adds that:

1. At launch, agents spawned by the CLI and main sessions started with extra flags or behaviour env are recorded as JSON
   files in `<state>/launches/`. Behaviour env is an allowlist read from the session's environment: a non-default
   `CLAUDE_CONFIG_DIR`, `CLAUDE_ORCHESTRATOR`, `HERDR_AGENT_AUTO_TRUST`, `HERDR_AGENT_MAX_DEPTH` and every `HERDR_AGENTS_*`
   variable. It is passed to the new tab on restore, so e.g. `CLAUDE_ORCHESTRATOR=off` survives a restart.
2. On Herdr start it polls for up to the grace period (600 s) for the native relaunches. A pane whose `claude` process is
   missing the recorded flags is replaced: a new tab with the recorded env, the old pane closed, and
   `claude --resume <session> <original flags>` started in it. Spawn records get their agent directory and `--settings` file
   recreated.
3. Panes that are healthy, busy, working or running a different session are left alone and never killed. Records with no
   matching pane are dropped after two startups. A main session the user quit (SessionEnd `prompt_input_exit` or `logout`)
   whose pane sits at a shell is not reopened and its record is dropped; a Herdr shutdown does not count as quitting.

Replacing a relaunched pane appends a new tab; tab order and any splits around the old pane are not kept.

**Turning restore off.** The two mechanisms are independent: `[session] resume_agents_on_restore = false` in Herdr's
`config.toml` disables only Herdr's native resume. The package's restore does not read it as an opt-out (it exists exactly
to fix sessions that native resume brings back without their flags and env) and still relaunches recorded sessions. To
disable the package's restore, set `HERDR_AGENTS_RESTORE=off` in the Herdr server's environment; to stop recording new
sessions, set `HERDR_AGENTS_RECORD=off`.

```
herdr-agent herdr status [--json]     # records and how each one currently matches a pane
herdr-agent herdr startup --dry-run   # one pass, prints decisions, changes nothing
```

Logs: `<state>/restore.log` (and `$HERDR_PLUGIN_STATE_DIR/restore.log` when Herdr sets it). The `startup` hook detaches into the
background when Herdr runs it and always exits 0.

### Orchestrator kinds (0.2.0)

Inside Herdr, main routes work to eleven orchestrator agents (`triage`, `research`, `planner`, `design`, `critic`, `implementer`,
`verify`, `reproducer`, `test-strategy`, `test-review`, `review`), each started with `--agent herdr-agents:<name> --kind <kind>`. The Reproducer
(`reproducer-orchestrator`) reproduces a reported bug without fixing it: main, the Planner, Research and the Implementer may
start it; it reads code through `readonly` agents, runs the repro through `verifier` agents that never change tracked files,
writes `reproduction/<slug>.md` and ends with `reproduced`, `not_reproduced` or `cannot_reproduce` (blocked). Test Strategy
(`test-strategy-orchestrator`, started by the Planner before the Critic) proposes contract, integration or e2e test tasks only where a
change crosses modules and ends with `proposed` or `not_needed`. Test Review (`test-review-orchestrator`, started by the Implementer
when tests were written and it decided the review is needed) statically checks that the tests verify the required behaviour and ends with `passed` or `issues_found`. An allow-list decides who may launch whom (`run`/`spawn`
`--kind`, leaf kinds `readonly`, `writer`, `worker`, `vault`, `verifier`). Orchestrators run interactively (`--interactive`), end
with `herdr-agent done --status <s> --result-file <f>`, keep their files in `.agent-session/<session>/<task>/`
(`--task SLUG`, `herdr-agent artifacts`) and may write only there: the write guard covers the file tools, and the Bash guard (Bash and Monitor) allows orchestrators only read-only commands, test runners and the herdr-agent, agent-report and vault CLIs, with redirects limited to the artifacts directory, a temp directory or `/dev/null`. The Implementer may write only `prompts/` and `implementation-<n>.md` there. Focus follows
the active agent (`--focus auto|always|never`); `gc --orphans` and `gc --artifacts` clean up. Needs `version --json` integration 3;
agent-verify-loop >= 0.5.0 and agent-vault >= 0.3.1 use `--kind`. A role launched without `--kind` keeps its 0.1.2 tools; only
`--kind worker` disables editing, and `HERDR_AGENTS_POLICY=legacy` lifts that too. `herdr-agent done` also leaves a durable
done record (schema 1) in the task's artifacts dir and in the state dir's `done/<root session>/` index. Details:
`docs/DESIGN.md` sections 13 and 14, `docs/TASKS-FORMAT.md`.

### Test Review and Verify: the Implementer decides (0.7.0)

When all tasks pass, the Implementer reads `git status` and `git diff` of every changed repo (untracked files included, not
just the writers' reports) and makes two decisions. **The default is to run both, and any doubt means run.**

- **Verify** may be skipped only when every change is documentation (README, `docs/`, CHANGELOG, LICENSE), the project's own
  version number (manifests, version constants, its own lockfile entries, tests that assert it) or another very small edit that
  cannot change what the solution does, such as a typo in a comment. It is always required for program logic, dependencies,
  `scripts`, `exports`, configuration, CI, build files and database migrations, for Markdown that defines behaviour (`agents/`,
  `skills/`, `prompts/`), for a `fix-tasks-<n>.md` input from Verify, and for an unfinished task.
- **Test Review** is required when tests were written, unless the test edits do not change what is tested (a version string, a
  typo, formatting). This is independent of Verify, but when Verify is skipped the Test Review is skipped too.

The Implementer ends with `done` (Verify required) or `done_no_verify` (all tasks finished, Verify not needed), besides
`needs_plan` and `failed`. On `done_no_verify` main tells you and does not start Verify. If the Stop gate still reports the
changes as unverified, main runs the skip command the gate prints. If an earlier Implementer run with another status has no
Verify result `passed` or `declined` yet, main starts Verify instead, with both reports and any previous `verify-<n>.md`.

### Review orchestrator (0.5.0)

The Review orchestrator (kind `review`, agent `review-orchestrator`) lets you review code changes on a page that looks like
a GitHub pull request "Files changed" view, in the browser on this Mac or on a phone connected through Tailscale.

**When it starts.** Only when you ask for a code review (main routes e.g. "рев'ю" to it); never by itself after Verify. It
starts `herdr-agent review serve` for the working-tree changes (staged, unstaged and untracked files) against a base, prints the
URLs and waits. You comment on lines (a line with "+", a range with shift-click or a second tap), choose a verdict
(`approve`, `comment`, `request_changes`), a score 1-5 and press "Submit review". Comments are kept as a server-side draft, so a
reload or switching to the phone loses nothing.

**Statuses and the loop.** `done` statuses: `approved`, `fixes_needed`, `needs_plan`, `cancelled`. The orchestrator decides the
route on its own after Submit:

| status | when | what main does next |
|---|---|---|
| `fixes_needed` | a comment or the summary asks to change code | Implementer with `fix-tasks-<n>.md`, then Verify (first check, no earlier `verify-<n>.md`; not after `done_no_verify`) |
| `needs_plan` | score <= 2, or a different approach / architecture / changes outside the reviewed files | Planner with `review-<n>.md` |
| `approved` | no change requests | tell the user |
| `cancelled` | stopped without Submit, empty diff, git error | tell the user |

It writes `review-<n>.md` (verdict, score, route, comments with code excerpts), the server writes `review-<n>.json`, and for
`fixes_needed` it writes `fix-tasks-<n>.md` (one task per comment, `Source finding: C<k>: …`; a ` ```suggestion ` block becomes
a step). It never edits code and never starts the Implementer or the Planner.

#### `herdr-agent review`

```
herdr-agent review serve --repo ABS_PATH [--repo ABS_PATH]... [--base REF] --out ABS_PATH [--title TITLE]
                         [--expose {auto,tailscale-serve,tailnet-ip,off}] [--port PORT] [--no-open] [--idle-timeout S]
herdr-agent review url   --out ABS_PATH [--wait S]
herdr-agent review stop  --out ABS_PATH
```

| Option | Meaning |
|---|---|
| `--repo ABS_PATH` | git repo to review (repeatable). |
| `--base REF` | base ref; default: merge-base of `HEAD` and `origin/HEAD`, `main` or `master`. |
| `--out ABS_PATH` | result file `<dir>/review-<n>.json`; `review-<n>.draft.json` and `review-<n>.server.json` (mode 0600: pid, port, token, urls, warnings, expose, `tailscale_path`) go next to it. |
| `--title TITLE` | page title (default `Review: <repo names>`). |
| `--expose` | phone access: `auto` (`tailscale-serve` when Tailscale runs), `tailscale-serve`, `tailnet-ip`, `off`. Default `$HERDR_REVIEW_EXPOSE` or `auto`. |
| `--port PORT` | port on `127.0.0.1`; default `0` (any free port). |
| `--no-open` | do not open the local URL in a browser. |
| `--idle-timeout S` | stop after S seconds without requests; default `$HERDR_REVIEW_IDLE_TIMEOUT` or `86400`. |

- `serve` blocks until Submit. Stdout lines, flushed one by one: `review: ready`, `url: <local url>`, `url: <tailnet url>`
  (when there is one), and `warning: <text>` when needed.
- `serve` exit codes: `0` and `review: submitted <out>`; `2` usage; `3` git error (`review: git error: <msg>`) or an empty diff
  (`review: empty diff`, `--out` is not created); `4` and `review: stopped <reason>` (`stop`, `signal`, `idle-timeout`).
  SIGTERM, SIGINT and SIGHUP exit with `4` and remove the Tailscale mapping.
- `review url` waits (default 20 s) for `.server.json` and prints the same `url:` and `warning:` lines. Exit `0` has a URL; `4`:
  the server already exited or the wait ran out. `.server.json` stays after exit with `exited: <reason>`, so `url` then returns `4`
  quickly.
- `review stop` marks `stop_requested` in `.server.json`, checks with `ps` that the pid really is `review serve`, sends SIGTERM
  and exits `0` itself with `review: stop sent to pid <pid>` (or `review: not running…`); the `serve` process prints
  `review: stopped stop` and exits `4`. For a dead process it removes the Tailscale mapping itself.

#### Phone access (Tailscale)

By default (`auto`) the page is added to the same MagicDNS domain as the Herdr web UI under its own path, with
`tailscale serve --bg --set-path /herdr-review/<token> http://127.0.0.1:<port>/herdr-review/<token>`, so the root mapping of the
Herdr web UI is left alone. The URL is `https://<machine>.<tailnet>.ts.net/herdr-review/<token>/`; open it on the phone connected
to the tailnet, or inside the Herdr web UI.

- `HERDR_REVIEW_EXPOSE=tailnet-ip` serves on `http://<tailnet ip>:<port>/herdr-review/<token>/` instead (a second listener on the
  tailnet address, no Tailscale Serve); `off` serves on `127.0.0.1` only. When Tailscale is missing or not running, `auto` falls
  back with a `warning:` line and the page stays reachable on this Mac only.
- `HERDR_REVIEW_TAILSCALE` names the Tailscale binary. By default `tailscale` on `PATH`, then
  `/Applications/Tailscale.app/Contents/MacOS/Tailscale`; an empty value means "do not look for Tailscale".
- The mapping is removed when the server exits (Submit, `review stop`, a signal, the idle timeout). Stale `/herdr-review/` mappings
  of dead servers are cleaned at the next start. After `SIGKILL` or a reboot a mapping can survive; remove it by hand:

```
tailscale serve --https=443 --set-path /herdr-review/<token> off
```

**Never run `tailscale serve ... off` without `--set-path`, and never `tailscale serve reset`:** that removes the mapping of the
Herdr web UI too. The token is in `<out>.server.json` (`tailscale_path`).

#### Security model

- The server listens on `127.0.0.1` (plus the tailnet IP in `tailnet-ip` mode) and everything lives under
  `/herdr-review/<token>/`; the token is random and compared in constant time, anything else answers 404.
- The `Host` header must be one of the server's own names and the `Origin` of every write (`PUT /api/draft`, `POST /api/submit`)
  must match it too (403 otherwise). Responses carry `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and
  `X-Frame-Options: DENY`; there is no CSP.
- There is no login: any device in your tailnet that knows the URL with the token can open the page and submit a review. That is
  acceptable for a personal tailnet; do not use it on a shared one, and keep the URL private. The page shows your diff, so
  treat the URL like the code.
- The frontend is vanilla JS and hand-written CSS (no build step); syntax highlighting is a vendored highlight.js 11.12.0
  (BSD-3, `skills/herdr-agent/lib/herdragent/review/assets/vendor/`). Adding `?fixture=1` to the page URL opens a demo review with
  made-up data and no server writes (kept in the browser's `localStorage`).

#### Queued task notifications

A background task can finish just before a turn ends, leaving its notification queued; Claude Code then starts a new turn right after the Stop hook. The Stop hook records `pending_messages` in `result.json` and `turns.jsonl`, and `wait` keeps waiting for the next turn instead of closing the agent. After background tasks or queued notifications a result must also survive a settle window (`HERDR_AGENT_RESULT_SETTLE_S`, default 5 s) without a newer result or a new turn in the transcript. If the transcript stays silent for 30 s after a `pending_messages` result, that result is accepted. Agents without background tasks return at once.

#### Lost prompt fix

A new agent tab could stay empty (the prompt never reached Claude's input box) and the parent waited forever. Now `run`, `spawn`,
`send` and the automatic `continue` check that a turn started; if the agent is idle, its input box is empty and the transcript has
no user entry, the CLI re-sends the prompt (`<id>: prompt was lost, re-sending (k/n)`). `HERDR_AGENT_RESEND_ATTEMPTS` (default `2`,
`0` disables) sets the number of re-sends. When the prompt is still undelivered, the status is `error` and the exit code `1` with the
hint `re-send with herdr-agent send <id> --prompt-file <file>` (`<agent dir>/prompt.md` for spawn, `<agent dir>/undelivered-prompt.md`
for a lost `send` prompt); the tab is kept.

Since 0.6.0 a turn counts as started only on a positive signal: a user entry (not meta) or a queued prompt (`queue-operation`) in the transcript after the prompt, or a newer result. herdr's `idle` and `done` both mean "ready for input" (`unknown` too once the submit delays run out), so an agent that shows `done` after its SessionStart hooks is no longer taken as busy. Every prompt sent (`spawn`, `send`, automatic `continue`) is saved as `<agent dir>/last-prompt.md` and re-sends use it. An interactive `wait` also watches for a prompt lost after the start: when the agent is ready for input with an empty box and no signal `HERDR_AGENT_PROMPT_WATCHDOG_S` seconds (default 60) after the prompt, it re-sends the last prompt once (`prompt was lost after start, re-sending`) and notifies the user if that does not start a turn either. A `blocked` agent is left alone.

### Switching Claude profiles (0.6.1, changed in 0.6.3)

`herdr-agent switch-profile` moves a root session's live agent tree to another Claude profile (another
`CLAUDE_CONFIG_DIR`). It is called by the `/switch-profile` worker of
[claude-profiles](https://github.com/dmytromykhailiuk/claude-profiles) before the root session itself is relaunched;
agents do not run it.

```
herdr-agent switch-profile --root <root session id> --config-dir <dir> [--target-name <name>] [--check] [--json]
         [--hold-pid PID] [--working-timeout S]
herdr-agent switch-profile --root <root session id> --release
```

- `--config-dir ""` is the default profile: `CLAUDE_CONFIG_DIR` is removed from the agent's launch record instead of set.
- Every live agent of the tree (any depth) is relaunched deepest first with `--resume <same session id>`. Per agent: a
  working turn gets up to 30 s and a dialog up to 60 s to end; the launch record and `meta.json` get the new profile and
  `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1`; the old `claude` process (checked with `ps`) gets SIGTERM, a second one after
  15 s, never SIGKILL; only after it has exited does the new tab start, so two processes never write one transcript.
  An agent whose `claude` survives both signals is reported as failed and keeps running on the old profile.
- The relaunched agent gets one prompt matching what it was doing: continue an interrupted turn, ask a lost question again,
  or keep waiting without acting. An idle interactive agent whose last assistant entry since its last prompt is an API
  error (a usage limit, for example) is told to continue that turn instead of waiting. An agent that had already finished (a fresh `done.json`, or a fresh `result.json` with
  no background tasks or queued notifications) gets none. On resume the SessionStart hook lists the session's live
  sub-agents (`Live sub-agents of this session (...)`), so an orchestrator knows whom to `wait` for again.
- Every agent's cwd must be trusted in the target profile's `.claude.json`: an entry for the folder or a parent with
  `hasTrustDialogAccepted: true`. A folder with its own `.mcp.json` or MCP pre-approval in `.claude/settings.local.json`
  needs its own entry; when a parent is trusted in the target profile, the switch writes that entry itself (for exactly
  that folder, with a first-time backup `.claude.json.herdr-agent.bak`, logged as `auto-trusted <cwd>`), so the project's
  MCP servers start without a separate confirmation. The home folder never counts as such a parent, and
  `HERDR_AGENT_AUTO_TRUST=off` turns the write off. `--check` writes nothing. If any folder is untrusted or the write
  fails, the switch is refused: the command exits 8 and lists the folders under `untrusted`; run `claude` there once with
  that profile and accept the dialog. An entry already written stays when the switch stops later.
- While an agent is switched, `<agent dir>/switching.json` marks it: a parent's `wait` keeps waiting through the relaunch
  (no exit 5, no closing of its tree), and `send`, `keys`, `gc` and orphan sweeps leave it alone. A marker older than
  10 minutes, or one whose switching process is gone, is ignored.
- The command holds `<state>/restore.lock` for its whole run, so it never overlaps a Herdr restore or another switch
  (exit 8). `--check` validates and lists what would be switched, changing nothing and writing no marker.
- Tree marker `<state>/switching/<root session id>.json` (`target_config_dir`, `by_pid`, `by_pid_start`, ...): written
  after the lock and the untrusted check, valid while its process is alive with the same start time and under 3 hours
  old. `--hold-pid PID` keeps it after the command ends (the worker holds it until the root is relaunched);
  `--release` removes it. While it is valid, `herdr-agent run`/`spawn` from a session still on another profile exit 2
  (`a profile switch of this session tree is in progress`); agents already on the target profile are not affected.
- `--json` prints `{"switched": [...], "skipped": [...], "failed": [...], "untrusted": [cwd], "live": [id]}`, plus
  `error` when refused. `live` lists the agents still alive afterwards. A `failed` entry has `"fallback": "previous
  profile"` (relaunched on the old profile, alive) or `"dead": true`; a `switched` entry has `"prompt": "pending
  (blocked on a dialog)"` when the relaunch ended on a dialog (the tab is kept). Exit codes: 0 fine (also with no
  agents), 1 some agents failed, 2 usage, 8 refused (was 3 before 0.6.3, which clashed with `blocked`).
- A relaunch that fails is retried once on the previous profile (launch record and `claude_config_dir` restored from a
  snapshot); if that fails too, `meta.json` gets `switch_failed` and `wait` returns `dead` without closing the tree.
  `meta.json` also gets `relaunched_at_ns`, `relaunch_kept_result_ns` and `pending_switch_prompt`, which `wait` uses: no
  result older than the relaunch is returned as `done`, except the kept result (a non-interactive agent relaunched
  without a prompt because it already held a fresh uncollected result for its current prompt; its `written_at_ns` is
  `relaunch_kept_result_ns`, otherwise `null`), which is the answer to the current prompt until a later prompt hides it;
  a pending prompt is sent once when the agent is idle.
- Timeouts (seconds): `HERDR_AGENT_SWITCH_WORKING_S` (30), `HERDR_AGENT_SWITCH_BLOCKED_S` (60),
  `HERDR_AGENT_SWITCH_TERM_S` (15 per SIGTERM), `HERDR_AGENT_SWITCH_READY_S` (60), `HERDR_AGENT_SWITCH_POLL_S` (0.5), `HERDR_AGENT_SWITCH_UNKNOWN_S` (30, for herdr state `unknown`).

### agent-worktree integration (0.5.2)

When the `agent-worktree` plugin has an active task for the root session, herdr-agents reads its state file (read-only) and adapts three things:

- **Child tab cwd.** `run` and `spawn` start the tab in the task worktree when the requested cwd is in the main checkout of a repo of the task (`<main_root>/<rel>` becomes `<worktree>/<rel>`; a subdirectory that does not exist in the worktree falls back to the worktree root). Paths inside `.worktrees/`, `.agent-session/` and git-ignored paths are left alone, as are repos without a worktree yet. `meta.json` records `cwd_redirected_from`.
- **Artifacts stay in the main checkout.** The `.agent-session/` directory of a linked worktree is the one of the main checkout, so plans and results outlive `finish-task`.
- **`list --json`** rows carry `cwd` (realpath) and `root_session_id`, which agent-worktree uses to find agents still running in a worktree.

The state directory is `${AGENT_WORKTREE_STATE_DIR:-${XDG_STATE_HOME:-~/.local/state}/agent-worktree}`. A missing, corrupt or `finished` state means no task, and then nothing changes. Orchestrators may also run the read-only `agent-worktree status|map|list`, taken from the installed plugin in the Claude plugin cache.

### agent-worktree auto modes (0.6.0)

[agent-worktree](https://github.com/dmytromykhailiuk/agent-worktree#autonomy-modes) can start a task in `auto` or `full-auto` mode so the agents ask the user as little as possible (in `full-auto` the Planner also approves its own plan). agent-worktree owns the mode, its stop list and the permission hooks; herdr-agents reads the `autonomy` field of the task's state file (read-only, root session: `HERDR_ROOT_SESSION_ID`, then the hook payload's `session_id`, then `CLAUDE_CODE_SESSION_ID`) and adapts the orchestrators:

- **Task autonomy context.** Orchestrators and the main session get a block that starts with `Task autonomy (<mode>)`: the rules of their kind, which override the asking and approval steps of their prompt. The main session gets it after the context budget, so it is never cut. Each `agents/*.md` file has a `## Task autonomy` section that defers to it, and the orchestrator skill has an `## Auto modes` section for main (run Triage → Planner → Implementer → Verify without questions, no Verify after `done_no_verify`, end with a **Needs you** summary).
- **`pre-ask` hook.** A new PreToolUse hook (`^AskUserQuestion$`, `herdr-agent hook pre-ask`) denies AskUserQuestion to the kinds that may not ask: implementer, critic, test-strategy and test-review in both modes, and design and verify in `full-auto`. Triage, research, reproducer, planner, review and main may still ask (about an unclear task; the planner and design also for approval in `auto`, verify for escalation after the attempt cap). Manual installs re-run `herdr-agent setup`.
- **agent-report guard fix.** The Bash guard resolves `<config>/plugins/{cache,marketplaces}/agent-report` with `realpath` before comparing, so `agent-report note decision` works from orchestrators when the `plugins` directory is a symlink.

In `interactive` mode (the default, or without agent-worktree) the context and every prompt step are unchanged.

## Configuration

| Variable | Default | Effect |
|---|---|---|
| `CLAUDE_ORCHESTRATOR` | on | `off` disables the orchestrator text injection. |
| `HERDR_AGENTS` | on | `off` disables all herdr-agents hooks (session start, redirect, auto-allow, HTML pages). |
| `HERDR_AGENTS_HTML` | on | `off` stops the automatic HTML pages and `html_file` (see HTML reports). |
| `HERDR_AGENTS_REDIRECT` | on | `off` stops denying the Agent tool inside Herdr. |
| `HERDR_AGENTS_PASSTHROUGH` | `claude-code-guide,statusline-setup` | Comma-separated Agent `subagent_type`s that are not redirected. |
| `HERDR_AGENTS_AUTO_ALLOW` | on | `off` stops the pre-bash hook from auto-allowing `herdr-agent` commands. |
| `HERDR_AGENTS_BASH_GUARD` | on | `off` disables the orchestrator Bash guard. |
| `HERDR_AGENTS_POLICY` | enforced | `legacy` gives `--kind worker` agents their edit tools back. |
| `HERDR_AGENTS_RECORD` | on | `off` stops recording main sessions for restore. |
| `HERDR_AGENTS_RESTORE` | on | `off` disables the restore startup hook. |
| `HERDR_AGENTS_RESTORE_GRACE_S` | `600` | How long restore waits for native relaunches. |
| `HERDR_AGENTS_RESTORE_MAX_AGE_H` | `168` | Launch records older than this are pruned. |
| `HERDR_AGENT_MAX_DEPTH` | `2` | Maximum nesting depth of delegated agents. |
| `HERDR_AGENT_ROOT` | `$TMPDIR/herdr-agents` | Where agent directories live. |
| `HERDR_AGENT_AUTO_TRUST` | on | `off` stops auto-trusting a nested repo or worktree inside a trusted folder (and inheriting its MCP approvals), and stops `switch-profile` from writing a trust entry for a subfolder into the target profile. |
| `HERDR_AGENT_PROMPT_RE` | unset | Extra regex (`re.search` on the stripped last line) that marks a line as a shell prompt, for themes the built-in detection misses (it already knows `➜`, `❯`, `λ`, oh-my-zsh robbyrussell and lines ending in a prompt character). Used when waiting for a new tab's shell before starting an agent and when restoring panes. An invalid regex is logged once and ignored. |
| `HERDR_AGENT_SUBMIT_DELAYS` | `2,3,5,8,12` | Seconds between checks that a typed prompt was submitted. |
| `HERDR_AGENT_RESEND_ATTEMPTS` | `2` | How many times a lost prompt (idle agent, empty input box, no user entry in the transcript) is re-sent; `0` turns re-sending off. |
| `HERDR_AGENT_PROMPT_WATCHDOG_S` | `60` | Seconds after a prompt before an interactive `wait` re-sends it once when the agent is ready for input, its input box is empty and no turn started. |
| `HERDR_AGENT_RESULT_SETTLE_S` | `5` | Settle window in seconds before a result is accepted after background tasks or queued task notifications; non-numeric, `nan` and `inf` values are ignored, negatives count as `0`. |
| `HERDR_REVIEW_EXPOSE` | `auto` | Default of `review serve --expose`: `auto`, `tailscale-serve`, `tailnet-ip`, `off`. |
| `HERDR_REVIEW_IDLE_TIMEOUT` | `86400` | Default of `review serve --idle-timeout` (seconds without requests). |
| `HERDR_REVIEW_TAILSCALE` | auto-detect | Tailscale binary for the review page; empty = do not look for Tailscale. |
| `HERDR_AGENT_BIN` | the running CLI | Overrides the CLI path advertised to hooks and agents. |
| `HERDR_AGENT_BIN_DIR` | `~/.local/bin` | Directory of the `setup --only bin` link. |
| `HERDR_AGENTS_STATE_DIR` / `HERDR_AGENTS_DATA_DIR` | `~/.local/state/herdr-agents` / `~/.local/share/herdr-agents` | Launch records, `restore.log`, `cli.json` / the Herdr plugin copy. `XDG_STATE_HOME` and `XDG_DATA_HOME` apply. |
| `HERDR_AGENTS_PYTHON` | auto | Interpreter the shim re-executes with. |
| `HERDR_BIN_PATH`, `HERDR_CONFIG_PATH` | `herdr` on `PATH` | Herdr binary and `config.toml` location. |

`on` variables are switched off by `off`, `0`, `false` or `no`.

## Permissions

- **Auto-allow.** The PreToolUse `Bash` hook allows `herdr-agent` commands without a prompt when the first word resolves
  (realpath) to this CLI (absolute path, `~/…`, `$HERDR_AGENT`, or a name found on `PATH`) and the command has no shell
  metacharacters beyond plain `$VAR`. Allowed subcommands: `run`, `spawn`, `wait`, `send`, `status`, `result`, `list`, `screen`,
  `close`, `gc`, `path`, `version`, `review`. In plan mode only read-only roles (`explore`, `plan`, `--read-only`) and
  read-only subcommands are allowed; the command is parsed with the CLI's own parser (no option abbreviations), and a
  `run`/`spawn` with extra claude args after `--` or a `--permission-mode` other than `auto`, `default` or `plan` is not
  auto-allowed. Any doubt falls through to the normal permission flow.
- **`keys` is never auto-allowed**, nor `setup` and `hook`: answering a dialog is the user's decision.
- **Fallback rules.** If a Claude Code version ignores a hook `allow` (notably in plan mode), `herdr-agent setup --only perms`
  adds classic `Bash(<cli> run * )`-style allow rules.
- Agents run in auto permission mode by default; narrow tools with `-- --allowedTools Read Grep Glob --strict-mcp-config`.

## Doctor

```
herdr-agent doctor [--json]
```

Checks Python, Herdr version and its Claude integration, whether the shell is inside Herdr, hooks (warns about duplicates when
both the plugin and `setup` installed them), permission rules, the bin link, the Herdr plugin link, the CLI pointer,
another SessionStart hook that injects orchestrator rules (warning), `resume_agents_on_restore`, `claude`, and the number of launch records with the last restore log line. Exit 1 when a check fails.

## Uninstall

```
herdr-agent setup --uninstall [--only hook,perms,bin,herdr]
/plugin uninstall herdr-agents@herdr-agents
```

`--uninstall` removes only what setup wrote: its hooks and allow rules, the bin link, and the Herdr plugin link and copy. It
leaves Herdr's `config.toml` and the launch records (`<state>/launches/`) in place.

## Limitations

- Restoring a pane replaces it with a new tab; tab order and splits around it are lost.
- Restore depends on Herdr exposing panes and session ids after a restart; the pane id + cwd fallback covers the gaps. Main
  sessions are re-created with the behaviour env allowlist only; other wrapper-set env vars are not reproduced.
- Hook `allow` decisions and deny-reason compliance in plan mode are Claude Code behavior; use `setup --only perms` as a
  fallback.
- A plugin update changes the cache path of the CLI. A running session keeps the old path (it may disappear), and `setup --only
  herdr` must be rerun to repoint the Herdr plugin.
- Plugin and `setup` hooks together run twice (double injection). `doctor` warns; `setup --uninstall --only hook` fixes it.
- The orchestrator injection is on by default; set `CLAUDE_ORCHESTRATOR=off` if you do not want it.
- Other tools that dispatch custom agents through the Agent tool are redirected inside Herdr; they need to support
  `herdr-agent run --agent NAME` or be listed in `HERDR_AGENTS_PASSTHROUGH`.
- The Herdr plugin link is global to your OS user.

## Development

```
python3 -m unittest discover -s tests
```

Tests use a fake `herdr` (`tests/fakes/herdr`) and never touch a real Herdr. The design is in [docs/DESIGN.md](docs/DESIGN.md).

## License

MIT
