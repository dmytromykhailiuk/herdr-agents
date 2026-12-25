# herdr-agents — implementation plan

New repo: `/Users/dmitromykhailiuk/Desktop/npm-packages/herdr-agents` (own git repo, MIT, Python 3.10+ stdlib only,
Claude Code plugin + `setup|doctor` fallback, a bundled Herdr plugin). Layout and conventions mirror `agent-vault`
(plugin.json/marketplace.json/hooks.json with `${CLAUDE_PLUGIN_ROOT}`, skill-embedded CLI with a `bin/` shim and
`lib/` package, `setup.py` regex-identity hook merge, CI unittest on 3.10–3.13). `util`-style helpers (`atomic_write`,
`read_json`/`write_json`, `.bak` + atomic settings write, dry-run) are copied from `claude-profiles`.
Nothing in the user's `~/.claude` or `~/.config/herdr` is touched by this task.

---

## 1. Key decisions (with justification)

| # | Decision | Why |
|---|---|---|
| D1 | **Model-facing CLI path = the absolute path printed by the SessionStart hook** (the realpath of the CLI that runs the hook, i.e. `${CLAUDE_PLUGIN_ROOT}/skills/herdr-agent/bin/herdr-agent` or the skills.sh copy). Override with `HERDR_AGENT_BIN`. The hook also appends `export HERDR_AGENT=<path>` to `$CLAUDE_ENV_FILE` (when Claude provides it) so other tools can use `$HERDR_AGENT`. `herdr-agent path` prints it. Optional `setup --only bin` symlinks `~/.local/bin/herdr-agent` for humans/other tools. | The plugin cache path is versioned and changes on every `/plugin update`; regenerating it per session is always correct. No PATH dependency. Permission auto-allow (D3) matches by realpath, so version changes never break it. Other tools (verify-loop style) keep their own override (`VERIFY_HERDR_AGENT`) and can default to `$HERDR_AGENT` / `command -v herdr-agent`. |
| D2 | **Plan mode fix = 3 layers**: (a) built-in read-only roles `explore` and `plan`; (b) PreToolUse hook on `Agent|Task` that denies the call inside Herdr at depth 0 and returns the exact `herdr-agent run` command (prompt pre-written to a file); (c) injected "Herdr sub-agents" context section that maps Explore→`run explore`, Plan→`run plan --delegate` and states they are the plan-mode-safe equivalents. | Root cause: the built-in plan-mode reminder ("only use the Explore subagent type", "supersedes any other instructions") beats CLAUDE.md prose, and `herdr-agent run` looked non-read-only (auto mode, no read-only preset). A hook denial is a hard signal the model must react to; read-only roles remove the reason to avoid herdr-agent. |
| D3 | **No permission prompts for our CLI** via a PreToolUse `Bash` hook returning `permissionDecision: "allow"` for strictly parsed `herdr-agent` invocations (setup `perms` part still writes classic allow rules for non-plugin installs). In plan mode it allows only `run/spawn` with read-only roles plus read-only subcommands. | Plugins cannot ship `permissions.allow`; the hook works for plugin installs and in plan mode, and is narrower than a wildcard rule. Opt-out `HERDR_AGENTS_AUTO_ALLOW=off`. |
| D4 | **Resume = Herdr `[[startup]]` plugin relaunch (option A)**, not `pane report-agent -- <cmd>` (option B). | B conflicts with the official `herdr:claude` source, which re-reports on every Claude hook event (pane holder race, `resume_not_accepted`); B needs a plain command on PATH (forces the bin symlink), bans apostrophes (user `--append-system-prompt` text / args can contain them), ≤64 args/8 KiB, and cannot carry tab env without a wrapper; it would also need hooks inside every recorded session. A uses only documented primitives (startup hook, state dir, `pane list`, `pane process-info`, `tab create --env`, `agent start`), leaves Herdr's integration alone, and restores env. B stays a documented follow-up if the S0 spike shows a second source can hold the pane. |
| D5 | **State lives in the package state dir** `${HERDR_AGENTS_STATE_DIR:-${XDG_STATE_HOME:-~/.local/state}/herdr-agents}`, not `HERDR_PLUGIN_STATE_DIR`. | Records are written at spawn time from a Claude Bash call, where the Herdr plugin env is absent. The startup hook logs to `HERDR_PLUGIN_STATE_DIR` too (if set). |
| D6 | **Herdr plugin is installed from a stable copy**: `setup --only herdr` copies `herdr-plugin/` to `${XDG_DATA_HOME:-~/.local/share}/herdr-agents/herdr-plugin/`, rewrites `command[0]` to the absolute `sys.executable`, writes `<state>/cli.json` (CLI path + version), then `herdr plugin link <copy>`. `startup.py` reads `cli.json` (fallback `herdr-agent` on PATH) and execs `<python> <cli> herdr startup`. Every spawn refreshes `cli.json`. | Linking the versioned plugin cache dir would break after `/plugin update`. Records only exist after a spawn, so refreshing the pointer at spawn time keeps it current without side effects in hooks. Absolute python avoids launchd/PATH and the macOS `/usr/bin/python3` CLT stub. |
| D7 | **`[session] resume_agents_on_restore`**: add `= true` explicitly when the key is absent (setup and startup hook); if the user set it to `false`, keep it and warn (doctor + restore log). | Docs default is already on; writing it makes it visible as the user wanted, while never overriding an explicit opt-out. Python 3.10 has no `tomllib`, so editing is line-based. |
| D8 | **Generic launcher**: `<profile>-claude` wrapper logic removed. Profiles are carried via `CLAUDE_CONFIG_DIR` in the tab env; hints print `CLAUDE_CONFIG_DIR=<dir> claude --resume <sid>` when set. | `herdr agent start --kind claude` always runs the canonical `claude`; env is the only portable carrier. |
| D9 | **Orchestrator mode on by default**, opt-out `CLAUDE_ORCHESTRATOR=off` (also `0/false/no`). Herdr rules are injected even when orchestrator is off. | User decision. |

---

## 2. Repo tree

```
herdr-agents/
  .claude-plugin/plugin.json          name herdr-agents, version 0.1.0, description, author{name: dmytromykhailiuk}, license MIT, keywords
  .claude-plugin/marketplace.json     marketplace "herdr-agents", plugins[{name, source "./", description, version, category "productivity", keywords}]
  hooks/hooks.json                    plugin hooks (exact JSON in §4)
  skills/herdr-agent/SKILL.md         model-facing usage doc (ported, generic, no hardcoded path; roles explore/plan; --agent; --read-only)
  skills/herdr-agent/bin/herdr-agent  python shim: version check ≥3.10, sys.path += ../lib, core.CLI_PATH = abspath(__file__), cli.main()
  skills/herdr-agent/lib/herdragent/
    __init__.py        __version__ = "0.1.0"; INTEGRATION = 2
    core.py            env/config resolution, paths (ROOT, STATE_DIR, DATA_DIR, CLI_PATH, claude_config_dir()), CliError/die,
                       exit codes, atomic_write, read_json/write_json, log(), truthy/off() env parsing
    herdr.py           herdr CLI wrapper: HerdrError(code,msg), herdr(*args) (uses $HERDR_BIN_PATH or `herdr`), envelope parse,
                       agent_info, pane_exists, tab_info, pane_list, agent_list, process_info, shell_state, wait_shell_ready,
                       start_watchdog, screen
    trust.py           git_toplevel, git_main_worktree, claude_config_path (respects CLAUDE_CONFIG_DIR), is_trusted
    roles.py           role presets (explore, plan) + --read-only + --agent mapping → claude args and system-prompt addenda;
                       SYSTEM_PROMPT, READONLY_PROMPT, DELEGATE_PROMPT (CLI path substituted, no orchestrator-skill reference
                       hard-dependency)
    spawn.py           claim_id, sanitize_role, read_prompt, do_spawn (tab create, per-agent settings, agent start, prompt),
                       send_prompt, input_box, ensure_submitted; writes launch record via launches.record_spawn
    results.py         agent_dir/load_meta/save_meta/iter_metas, read_result, transcript_path_for(sid, config_dir),
                       transcript_last, is_api_error_entry, api_error_check, api_error_hint, emit
    waiting.py         do_wait, wait_turn (API-error auto-continue), close_agent (also launches.forget), finish
    commands.py        cmd_run/spawn/wait/send/keys/result/screen/status/list/close/gc/path/version
    cli.py             argparse: run/spawn/wait/send/keys/result/screen/status/list/close/gc/path/version,
                       setup/doctor, hook {session-start,pre-agent,pre-bash,stop}, herdr {startup,status};
                       hook/herdr/setup modules imported lazily; signal handling; bare `--` passthrough
    launches.py        launch-record store: record_spawn, record_session, forget, load_all, prune, update; claude argv
                       sanitizer (replayable-flag allowlist with arity); refresh cli.json pointer
    context.py         builds injected text: orchestrator body (from skills/orchestrator/SKILL.md, frontmatter stripped,
                       `{{HERDR_AGENT}}` substituted) + Herdr rules section + plan-mode mapping
    hooks/__init__.py
    hooks/common.py    read stdin payload safely, is_main_session(payload, env), in_herdr(env), emit_json, never-raise wrapper
    hooks/session_start.py  injection (startup|clear|compact) + CLAUDE_ENV_FILE export + main-session recording (all sources)
    hooks/pre_tool.py  pre-agent (Agent/Task redirect) and pre-bash (auto-allow, orchestrator Bash guard) decisions
    hooks/bash_guard.py  pure `check(command, env, kind, cwd)`: allow-list parser behind the orchestrator Bash guard
    hooks/stop.py      per-agent Stop hook (port of stop_hook.py) → result.md/result.json/turns.jsonl
    herdrconfig.py     config.toml path (HERDR_CONFIG_PATH | ~/.config/herdr/config.toml), line-based ensure_resume_on(),
                       reload_config()
    restore.py         startup hook: lock, ensure config, load/prune records, match panes, classify, relaunch, log; `herdr status`
    setup.py           setup/doctor: parts hook,perms,bin,herdr; plugin-bundle detection; settings merge; bin symlink;
                       herdr plugin copy+link; installed.json
  skills/orchestrator/SKILL.md        generic orchestrator rules (no vault/vloop/task-*; `{{HERDR_AGENT}}` placeholder)
  herdr-plugin/herdr-plugin.toml      Herdr plugin manifest (§6)
  herdr-plugin/startup.py             tiny launcher: resolve CLI via <state>/cli.json → exec `<py> <cli> herdr startup`
  tests/_base.py                      temp HOME/XDG/TMPDIR/CLAUDE_CONFIG_DIR isolation, PATH with tests/fakes first, env scrub,
                                      helpers run_cli(), run_hook(payload, env), fake-herdr state accessors
  tests/fakes/herdr                   fake herdr CLI (python, state in $FAKE_HERDR_STATE JSON, call log) — contract §8
  tests/fakes/claude                  `claude --version` only (doctor)
  tests/fixtures/config-*.toml        herdr config variants (none, no [session], commented key, explicit false, explicit true)
  tests/fixtures/transcripts/*.jsonl  normal / api-error / synthetic-non-error transcripts
  tests/test_fake_herdr.py            the fake honours its contract
  tests/test_cli.py                   run/spawn/wait/send/close/gc/list/path flows on the fake
  tests/test_roles.py                 role presets, --read-only, --agent, permission-mode precedence, disallowed merge
  tests/test_results.py               stop hook output, transcript fallback with CLAUDE_CONFIG_DIR, API-error detection
  tests/test_launches.py              record/forget/prune/supersede, argv sanitizer table tests, cli.json refresh
  tests/test_hooks_session_start.py   injection matrix, JSON shape, path substitution, CLAUDE_ENV_FILE, recording
  tests/test_hooks_pre_tool.py        Agent deny matrix + reason text + prompt file; Bash allow matrix
  tests/test_setup.py                 idempotency, dry-run, uninstall, foreign hooks kept, path change, bundle skip,
                                      bin clobber refusal, herdr config edits, plugin copy/link calls, doctor output
  tests/test_restore.py               restore algorithm scenarios on the fake (§7)
  tests/test_versions.py              plugin.json == marketplace.json == herdr-plugin.toml == __version__
  .github/workflows/test.yml          ubuntu-latest, python 3.10–3.13, `python -m unittest discover -s tests -v`
  .gitignore                          __pycache__/ *.pyc .DS_Store
  README.md  CHANGELOG.md (## Unreleased / ## 0.1.0)  LICENSE (MIT)
```

Not packaged: `~/.claude/hooks/herdr-agent-state.sh` (Herdr-owned integration), user's `auto_resume.py`/launchd plists,
vault/vloop/taskflow couplings, `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS`.

---

## 3. Module responsibilities

### CLI (port of `~/.claude/skills/herdr-agent/bin/herdr-agent`, 1096 lines → modules above)
Behaviour, exit codes (0,1,2,3,4,5,6,7,130), id scheme `<role>-<6hex>`, runtime dir
`${HERDR_AGENT_ROOT:-$TMPDIR/herdr-agents}/<id>/` (meta.json, prompt.md, settings.json, result.md/json, turns.jsonl),
depth gates (`HERDR_AGENT_MAX_DEPTH` default 2, `HERDR_AGENT_MAY_DELEGATE`), trust refusal, shell-ready wait + Enter
watchdog, API-error auto-continue, close-only-what-we-created: **unchanged**. Changes:
- Stop hook: per-agent `settings.json` command becomes `'<sys.executable>' '<CLI_PATH>' hook stop` (no separate file).
- Transcript fallback: `transcript_path` from result.json first, else glob `<CLAUDE_CONFIG_DIR or ~/.claude>/projects/*/<sid>.jsonl`
  using `meta.claude_config_dir` (bug fix).
- `claude_command()` removed; hints use `CLAUDE_CONFIG_DIR=<dir> claude --resume <sid>` when a config dir is set.
- `DELEGATE_PROMPT` embeds `CLI_PATH`; references "the model/effort guidance in the herdr-agent skill" (matrix copied into
  SKILL.md) instead of requiring the orchestrator skill.
- New options on run/spawn: `--agent NAME` (passes `--agent NAME` to claude; role defaults to NAME sanitized),
  `--read-only` (applies the read-only preset to any role). Roles `explore`/`plan` imply `--read-only`.
- `--disallowedTools` is passed as one comma-joined argument and merged with any user `--disallowedTools` after `--`.
- After a successful `agent start`: `launches.record_spawn(meta, claude_args, tab_env)`; on close/gc: `launches.forget(sid)`.
- New subcommands: `path` (prints CLI_PATH), `version [--json]` (version + integration number).

### roles.py — presets
| role / flag | permission mode | disallowed tools | system prompt addendum |
|---|---|---|---|
| default (any role) | `auto` (unchanged) | – | SYSTEM_PROMPT |
| `explore`, or `--read-only` | `auto` | `Edit,Write,NotebookEdit,Agent,Task,EnterPlanMode,ExitPlanMode` | + READONLY_PROMPT ("read-only research: never modify files or state; no installs, commits, writes; report findings with paths/lines") |
| `plan` | `auto` | same as explore | + READONLY_PROMPT + PLAN_PROMPT ("return a step-by-step plan, critical files, trade-offs, risks") |
`--permission-mode plan` is deliberately NOT used: a sub-agent in plan mode gets the plan-mode reminder and ends turns with
`ExitPlanMode`, which opens a dialog (exit 3). `--delegate` with read-only roles keeps `Agent` disallowed (it delegates via
herdr-agent Bash). User args after `--` still win for `--permission-mode` (existing precedence rule).

Plan role guardrails (0.1.2): `PLAN_PROMPT` tells the planner to honour the agent-vault project guardrails from the
SessionStart context, run the command from the `Guardrails CLI:` context line for touched files, name
each applicable guardrail in the plan and flag ADR/convention changes as proposals. Bash allow-listing in `hooks/pre_tool.py`
also auto-allows, for read-only agents (`HERDR_AGENT_READ_ONLY=1`), one unchained absolute `.../skills/vault/bin/vault` call with a read-only subcommand (`guardrails|search|lessons|resolve|covering|status`).
The vault path must resolve (`os.path.realpath`, symlinks followed) to an existing regular file inside an agent-vault
plugin install root, `<config>/plugins/cache/agent-vault/` or `<config>/plugins/marketplaces/agent-vault/` (`<config>` =
`$CLAUDE_CONFIG_DIR` or `~/.claude`, realpath'd), and neither the invoked path nor its real path may lie inside the
session cwd (payload `cwd`) or `$CLAUDE_PROJECT_DIR`, so a repo cannot ship its own `skills/vault/bin/vault` (or a
symlink to one) and get it run unprompted. A local agent-vault source checkout (e.g. `~/Desktop/npm-packages/agent-vault`)
is not auto-allowed; its calls fall back to the normal permission prompt. `HERDR_AGENT_READ_ONLY` is set only by
`spawn.py` for read-only roles: `validate_env` rejects any user `--env HERDR_*` override (exit 2).

### launches.py — launch records (session recorder store)
`<state>/launches/<session_id>.json`, schema v1:
`{v, kind: "spawn"|"session", session_id, name (agent id or null), label, cwd, workspace_id, pane_id (from HERDR_PANE_ID / tab
create result, never constructed), tab_id, claude_config_dir, env {KEY: VAL} (HERDR_AGENT_* + user --env + CLAUDE_CONFIG_DIR),
args [sanitized claude args without --session-id/--resume/--settings], settings (dict content of per-agent settings for kind spawn),
agent_dir, marker (argv token that proves a correct launch: `--name <id>` for spawns, first recorded flag for sessions),
created_at, updated_at, restored_count, unmatched_startups}`.
- `record_spawn` / `record_session` (supersede: delete other records with the same `pane_id`), `forget(sid)`, `prune(max_age_h)`
  (default 168 h; also drops records whose transcript no longer exists; drops after 2 unmatched startups).
- Argv sanitizer (for main sessions): keep only `--model 1, --effort 1, --agent 1, --permission-mode 1, --settings 1,
  --append-system-prompt 1, --system-prompt 1, --add-dir 1+, --allowedTools/--allowed-tools 1+, --disallowedTools/--disallowed-tools 1+,
  --mcp-config 1+, --strict-mcp-config 0, --dangerously-skip-permissions 0, --name 1, --plugin-dir 1, --setting-sources 1`
  (forms `--x=v` and `--x v`); drop `-p/--print` sessions entirely, drop `--resume/-r, --continue/-c, --session-id, --fork-session`,
  positional prompts and unknown flags.
- `refresh_pointer()` writes `<state>/cli.json {cli, python, version}` if changed.

### hooks/session_start.py
Input: SessionStart payload (`session_id, source, cwd, transcript_path, agent_id?, agent_type?`).
1. Never raises; exit 0 always; `HERDR_AGENTS=off` → no-op.
2. **Export**: if `CLAUDE_ENV_FILE` set and HERDR_ENV=1 → append `export HERDR_AGENT='<CLI_PATH>'` (once per file).
3. **Inject** (only `source ∈ {startup, clear, compact}`, main session = depth 0/empty, entrypoint not `sdk*`, payload without
   `agent_id`/`agent_type`): text = [orchestrator core if not `CLAUDE_ORCHESTRATOR` off] + [Herdr section if HERDR_ENV=1].
   Since 0.2.1 the core is the orchestrator skill body up to its `## Reference` heading (with `{{SKILL_PATH}}` replaced
   by the skill's absolute path, so the model can read the Reference on demand) followed by a short Herdr section (CLI path,
   Agent tool blocked, folder trust); without the core (orchestrator off or skill missing) the full Herdr section below is
   used. Claude Code caps `additionalContext` at 10,000 characters and shows only a 2,000-character preview of longer text,
   so the result is kept under `CONTEXT_BUDGET` (8,000) and Routing and Plan mode end before character 2,000
   (`tests/test_context.py`). Text over budget is cut at the last section heading that fits and ends with
   `Full rules: <skill path>`.
   Output `{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"<text>"}}`; print nothing when text empty.
4. **Record** (any source, HERDR_ENV=1, HERDR_PANE_ID set, `HERDR_AGENT_ID` unset, not sdk, `HERDR_AGENTS_RECORD` not off):
   get the claude argv from `herdr pane process-info --pane $HERDR_PANE_ID` (foreground process whose argv0/name is `claude`),
   fallback `ps -o args= -p` walking ppid ≤4 levels; sanitize; needs-record = sanitized args non-empty or
   `CLAUDE_CONFIG_DIR` set and ≠ `~/.claude`; record (or drop the pane's stale record when not needed). 2 s budget for herdr calls.

Herdr section text (generic port of CLAUDE.md "Sub-agents" lines 3-14):
- Inside Herdr, run every sub-agent with `<CLI> run <role> ...`, never the built-in Agent tool; each agent gets its own tab that
  closes when it finishes. The Agent tool is blocked by a hook here.
- Plan mode included: Explore → `<CLI> run explore --model <m> --prompt-file <f>`, Plan → `<CLI> run plan --delegate --model opus
  --prompt-file <f>`. Both roles are read-only (edit tools disabled) and are the plan-mode equivalents of the built-in agents;
  running them does not violate plan mode.
- Parallel agents: one Bash call per agent with `run_in_background: true`.
- Never answer a sub-agent's permission or folder-trust dialog yourself; show it and ask (exit 3).
- Before the first agent in a folder Claude Code has never opened, ask the user to run `claude` there once and accept trust.

### hooks/pre_tool.py
**pre-agent** (matcher `^(Agent|Task)$`). Deny iff: HERDR_ENV=1, `HERDR_WORKSPACE_ID` set, `HERDR_AGENTS`/`HERDR_AGENTS_REDIRECT`
not off, entrypoint not sdk, and (depth 0 or (depth ≥1 and `HERDR_AGENT_MAY_DELEGATE=1`)), and `subagent_type` not in
`HERDR_AGENTS_PASSTHROUGH` (default `claude-code-guide,statusline-setup`). Otherwise exit 0 silently (fail-open on any error).
On deny: write `tool_input.prompt` to `<state>/prompts/<tool_use_id or uuid>.md`; map `subagent_type`:
`Explore`→`explore`, `Plan`→`plan --delegate` (only if depth+1 < max), `general-purpose`/missing→`general`, other→`<sanitized> --agent <type>`;
map `model` (if given) and `effort`; output:
```json
{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny",
 "permissionDecisionReason":"Inside Herdr, sub-agents run through herdr-agent, not the Agent tool (this includes plan mode). Run this Bash command instead (run_in_background: true; one Bash call per agent for parallel work): '<CLI>' run explore --model haiku --prompt-file '<file>'. The explore/plan roles are read-only (Edit/Write/NotebookEdit disabled) and are the plan-mode equivalents of the built-in Explore/Plan agents. Its stdout is the agent's final report."}}
```
**pre-bash** (matcher `^(Bash|Monitor)$`; the auto-allow below is Bash-only). Fast path: return unless `"herdr-agent"` occurs in the raw stdin. Allow iff: `HERDR_AGENTS_AUTO_ALLOW`
not off; `shlex.split` succeeds; no shell metacharacters outside quotes (`; & | \` $( > < \n`) — exception: none; argv[0]
realpath == CLI realpath (or the `~/.local/bin` symlink resolving to it, or `$HERDR_AGENT` literal expanded by the hook);
subcommand ∈ {run, spawn, wait, send, status, result, list, screen, close, gc, path, version}; in plan mode
(`permission_mode == "plan"`) only {run, spawn} with role explore|plan or `--read-only`, plus wait/status/result/list/screen.
`keys` is never auto-allowed (it answers dialogs; user decision). Output
`{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"allow","permissionDecisionReason":"herdr-agent (herdr-agents plugin)"}}`.
Budget: < 100 ms (lazy imports; measured in a test).

### hooks/stop.py
Port of `stop_hook.py` unchanged in behaviour (atomic result.md then result.json, turns.jsonl, never fails the turn,
`hook-errors.log`). Uses `dict(a, **b)` style compatible with 3.10.

It also writes `pending_messages: bool` into `result.json` and `turns.jsonl`: `true` when the payload carries a non-empty
`pending_notifications`, or when the newest `queue-operation` in the transcript tail (last 1 MiB, then the last 400 lines) is an
`enqueue`, or a `dequeue` not older than the newest assistant entry with no `user` entry after it (a `user` entry after the
dequeue is the dequeued notification already delivered into the turn that is ending, so nothing is pending). Any error gives `false`.

`do_wait` therefore does not treat such a result as final. A result with `pending_messages` waits for the next turn; if the
transcript shows no `user`/`assistant`/`dequeue` entry newer than the result for 30 s, the result is accepted and the 5 s settle is
skipped. A result that follows background tasks, a `pending_messages` result or one with queue operations in this wait goes
through a settle window (`HERDR_AGENT_RESULT_SETTLE_S`, default 5 s): a newer `result.json` or a new turn in the transcript in
that window rejects the result (and resets the "background tasks noted" state, so the idle fallback still works if the new
turn is interrupted). Plain agents without background tasks or queue operations return at once. If the agent is gone, a fresh
result is re-read once and then accepted. `wait_interactive` is unchanged.

### setup.py — `herdr-agent setup|doctor`
`setup [--scope user|project] [--only hook,perms,bin,herdr] [--uninstall] [--dry-run] [--force]`, default parts
`hook,perms,herdr` (`bin` opt-in), user scope = `${CLAUDE_CONFIG_DIR:-~/.claude}/settings.json`, project scope =
`<git toplevel>/.claude/settings.json` (hook/perms only).
- Plugin bundle detection (`.claude-plugin/plugin.json` three levels above `bin/`): skip `hook` (plugin supplies it) and print why.
- **hook**: identity regex `HOOK_CMD_RE = r"/bin/herdr-agent'?\"?\s+hook\s+(session-start|pre-agent|pre-bash)\b"`;
  `_strip_hooks` removes ours from SessionStart and PreToolUse (dropping empty groups/keys), `_add_hooks` = strip then append
  the three groups of §4 with `'<CLI_PATH>'` quoted. Idempotent; path-change safe.
- **perms**: dedupe-append `Bash(<cli> run *)`, `Bash(<cli> spawn *)`, `wait/send/status/result/list/screen *` for both the
  `~/...` form and the absolute form (agent-vault `_perm_path`), and for the bin symlink path when present.
- **bin**: symlink `${HERDR_AGENT_BIN_DIR:-~/.local/bin}/herdr-agent` → CLI_PATH; refuse to clobber a non-symlink or a foreign
  symlink without `--force`; PATH hint.
- **herdr**: copy `herdr-plugin/` atomically (`dir.new.<pid>` → rename) to `<data>/herdr-plugin`, rewrite `command[0]` to
  `sys.executable`; `refresh_pointer()`; `herdrconfig.ensure_resume_on()`; `herdr plugin list` → `herdr plugin link <copy>` if not
  linked (or linked elsewhere: unlink + link); `herdr server reload-config` if config changed (ignore "no server").
  Requires `herdr --version` ≥ 0.9.2 else error with hint.
- Settings writes: no-op if unchanged; `--dry-run` prints the resulting JSON/diff and planned actions; one-time `.bak` next to the
  realpath; atomic write preserving mode (claude-profiles `_write_settings`).
- `installed.json` in state dir: parts, settings path, cli, bin link, herdr plugin dir, version.
- `--uninstall`: strip hooks/perms, remove our symlink only, `herdr plugin unlink <id>`, remove the copied plugin dir; leave
  `config.toml` (key equals Herdr's default) and launch records (print their path).
- **doctor** (`--json`): python ≥3.10; `herdr` found and ≥0.9.2; `herdr integration status` reports claude integration current
  (needed for native session refs); HERDR_ENV/HERDR_WORKSPACE_ID in this shell; hook count per settings file (0, 1, duplicates when
  plugin + setup both installed → warn); perms present; bin link valid; Herdr plugin linked, enabled, dir exists, `cli.json` points
  to an existing CLI; `resume_agents_on_restore` state (absent/true/false→warn); `claude --version` present; record count and last
  restore log line. Non-zero exit on any failure.

### herdrconfig.py
`ensure_resume_on(path) -> changed: bool`: absent file → create with `[session]\nresume_agents_on_restore = true\n`; no `[session]`
table → append it; table present without the key (commented default lines ignored) → insert key after the header; key true →
no-op; key false → no change, return warning. One-time `.bak`, atomic write. `reload_config()` = `herdr server reload-config`,
errors ignored when no server runs.

---

## 4. Exact hook JSON

`hooks/hooks.json` (plugin):
```json
{
  "description": "Run Claude sub-agents in Herdr tabs: inject orchestrator and Herdr rules at session start, record launches for restore, redirect the Agent tool to herdr-agent inside Herdr, and allow herdr-agent commands without prompts.",
  "hooks": {
    "SessionStart": [
      {
        "matcher": "^(startup|resume|clear|compact)$",
        "hooks": [
          {"type": "command", "command": "\"${CLAUDE_PLUGIN_ROOT}/skills/herdr-agent/bin/herdr-agent\" hook session-start", "timeout": 10}
        ]
      }
    ],
    "PreToolUse": [
      {
        "matcher": "^(Agent|Task)$",
        "hooks": [
          {"type": "command", "command": "\"${CLAUDE_PLUGIN_ROOT}/skills/herdr-agent/bin/herdr-agent\" hook pre-agent", "timeout": 5}
        ]
      },
      {
        "matcher": "^(Bash|Monitor)$",
        "hooks": [
          {"type": "command", "command": "\"${CLAUDE_PLUGIN_ROOT}/skills/herdr-agent/bin/herdr-agent\" hook pre-bash", "timeout": 5}
        ]
      }
    ]
  }
}
```
`setup` writes the same three groups into settings.json with `'<abs CLI_PATH>' hook <name>` commands.

Per-agent `settings.json` (written by spawn, unchanged shape):
```json
{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "'<python>' '<CLI_PATH>' hook stop", "timeout": 30}]}]}}
```

### Integration contract (`version --json` → `integration: 3`)

- Env: `HERDR_AGENT`, `HERDR_AGENT_DEPTH` (0/empty = main session, ≥1 = sub-agent), `HERDR_PARENT_SESSION_ID`,
  `HERDR_ROOT_SESSION_ID` (new in integration 2), `AGENT_VAULT_DIR`/`CLAUDE_VAULT_DIR` forwarding (new in 2).
- Exit codes: 0 done, 1 error/busy, 3 blocked, 4 timeout, 5 dead, 6 no_result, 7 api_error, 130 interrupted; `--json` may carry
  `hint` and `api_error`.
- Agent names map to `run <bare role> --agent <listed agent name>`: a `plugin:` prefix is stripped for the role only
  (`run vault-keeper --agent agent-vault:vault-keeper` for plugin installs, `run vault-keeper --agent vault-keeper`
  otherwise; same for `verify-*`). In plan mode the pre-bash hook auto-allows `run vault-keeper` only with `--read-only`
  (the generic read-only check, no vault special case). The pre-agent redirect of `Agent(vault-keeper)` appends
  `--read-only` only when the payload `permission_mode` is `plan` and the prompt has a line `Operation: search`; outside
  plan mode search runs without it so its file-back step can edit notes, and any other operation never gets it (so it
  needs normal approval in plan mode). The pre-agent redirect of `Agent(vault-reviewer)` (bare or namespaced, e.g.
  `agent-vault:vault-reviewer`) always appends `--read-only` in every permission mode (the role is read-only by contract
  and agent-vault dispatches it with `--read-only`), so plan mode auto-allows it.
- `setup` prints and `doctor` reports a warning when another SessionStart hook in settings.json has a command mentioning
  `orchestrator` (the rules would be injected twice); foreign hooks are never removed.
- New in 3: env `HERDR_AGENT_KIND`, `HERDR_AGENT_PARENT_ID`, `HERDR_ARTIFACTS_DIR`, `HERDR_AGENT_INTERACTIVE`; CLI `--kind`, `--interactive`,
  `--focus`, `--task`, `--artifacts-dir`, `done`, `artifacts`, `gc --orphans|--artifacts`. Compat: agent-verify-loop >= 0.5.0 and
  agent-vault >= 0.3.1 pass `--kind`.
- Consumers warn and fall back when `integration` is lower than what they need.

---

## 5. Configuration / environment variables

| var | default | meaning |
|---|---|---|
| `HERDR_ENV`, `HERDR_WORKSPACE_ID`, `HERDR_TAB_ID`, `HERDR_PANE_ID`, `HERDR_BIN_PATH`, `HERDR_SOCKET_PATH` | Herdr | detection / API |
| `HERDR_AGENT_DEPTH`, `HERDR_AGENT_ID`, `HERDR_AGENT_DIR`, `HERDR_PARENT_SESSION_ID`, `HERDR_AGENT_MAY_DELEGATE` | set in agent tabs | unchanged semantics |
| `HERDR_AGENT_KIND` | set in agent tabs | the agent's kind (see section 13); absent in main sessions |
| `HERDR_AGENT_PARENT_ID` | set in agent tabs | agent id of the launching agent, when it is an agent; drives cascading close |
| `HERDR_ARTIFACTS_DIR` | set for orchestrators and interactive agents | `.agent-session/<root_sid>/<slug>/`; the only place the R8 write guard lets orchestrator kinds write |
| `HERDR_AGENT_INTERACTIVE` | set for `--interactive` agents | `1` when the parent waits for `done` |
| `HERDR_AGENTS_POLICY` | (kinds enforced) | `legacy` restores the old worker tools (no `--disallowedTools` on an explicit `--kind worker`) |
| `HERDR_ROOT_SESSION_ID` | set in agent tabs | Claude session id of the depth-0 root: the inherited value, else the spawner's `CLAUDE_CODE_SESSION_ID`. Consumers attribute child edits to it, falling back to `HERDR_PARENT_SESSION_ID` |
| `AGENT_VAULT_DIR`, `CLAUDE_VAULT_DIR` | unset | forwarded into agent tabs when set in the spawner's environment |
| `HERDR_AGENT_MAX_DEPTH` | 2 | depth limit |
| `HERDR_AGENT_ROOT` | `$TMPDIR/herdr-agents` | per-agent runtime dirs |
| `HERDR_AGENT_BIN` | realpath of running CLI | path printed into context / Stop hook |
| `HERDR_AGENT` | (exported via CLAUDE_ENV_FILE and into every agent tab) | absolute path of the CLI for other tools; they resolve it as tool-specific override (e.g. `VERIFY_HERDR_AGENT`) → `HERDR_AGENT` → `herdr-agent` on PATH → `~/.claude/skills/herdr-agent/bin/herdr-agent` |
| `CLAUDE_ORCHESTRATOR` | on | `off/0/false/no` disables orchestrator injection |
| `HERDR_AGENTS` | on | master switch for all hooks (`off` = every hook no-op) |
| `HERDR_AGENTS_REDIRECT` | on | Agent-tool redirect |
| `HERDR_AGENTS_PASSTHROUGH` | `claude-code-guide,statusline-setup` | subagent types allowed through the Agent tool in Herdr |
| `HERDR_AGENTS_AUTO_ALLOW` | on | pre-bash auto-allow |
| `HERDR_AGENTS_BASH_GUARD` | on | `off` disables the orchestrator Bash guard (`pre-bash` deny path) |
| `HERDR_AGENTS_RECORD` | on | main-session recording |
| `HERDR_AGENTS_RESTORE` | on | startup restore |
| `HERDR_AGENTS_RESTORE_GRACE_S` | 600 | how long the startup hook polls for restored panes |
| `HERDR_AGENTS_RESTORE_MAX_AGE_H` | 168 | record expiry |
| `HERDR_AGENTS_STATE_DIR` | `${XDG_STATE_HOME:-~/.local/state}/herdr-agents` | records, prompts, cli.json, installed.json, restore.log |
| `HERDR_AGENTS_DATA_DIR` | `${XDG_DATA_HOME:-~/.local/share}/herdr-agents` | stable Herdr plugin copy |
| `HERDR_AGENT_BIN_DIR` | `~/.local/bin` | setup `bin` part |
| `HERDR_CONFIG_PATH` | `~/.config/herdr/config.toml` | Herdr's own override, honoured |
| `CLAUDE_CONFIG_DIR` | `~/.claude` | profile; carried to agent tabs and records |
| `HERDR_AGENT_PROMPT_WATCHDOG_S` | 60 | seconds after a prompt before an interactive `wait` re-sends it once (section 17) |

Env vars from Claude's `settings.json` `env` block reach hooks and the CLI; the Herdr startup hook sees the Herdr server env
(document: set restore vars in the shell that starts Herdr).

---

## 6. Herdr plugin

`herdr-plugin/herdr-plugin.toml`:
```toml
id = "dmytromykhailiuk.herdr-agents"
name = "herdr-agents"
version = "0.1.0"
min_herdr_version = "0.9.2"
description = "Relaunch herdr-agent and profile Claude sessions with their original flags and env after a server restart"
platforms = ["linux", "macos"]

[[startup]]
command = ["python3", "startup.py"]
```
(setup's copy has `command[0]` = absolute interpreter.) `startup.py` (≤40 lines, stdlib): resolve state dir → `cli.json` →
`os.execv(python, [python, cli, "herdr", "startup"])`; fallback `shutil.which("herdr-agent")`; if nothing found, log
"herdr-agents CLI not found; run herdr-agent setup --only herdr" to stderr (plugin log) and exit 0.

---

## 7. Resume algorithm (`herdr-agent herdr startup [--dry-run] [--grace S]`)

1. `HERDR_AGENTS_RESTORE=off` → exit 0. Take `fcntl.flock` on `<state>/restore.lock` non-blocking (handoff re-runs) → exit if held.
2. `ensure_resume_on()`; if changed → `herdr server reload-config`.
3. Load records; `prune()` (expired, transcript missing under the record's config dir). None left → exit.
4. `deadline = now + grace`. Loop every 1 s while pending and before deadline:
   - snapshot: `pane list` (all workspaces) + `agent list`; index by `agent_session.value` (sid), by `agent_name`, and by `pane_id`.
   - for each pending record, match: sid → else agent name (spawn records) → else recorded `pane_id` with the same cwd
     (pane ids are Herdr-issued public ids persisted in the layout; never constructed). No match → stay pending.
   - classify the matched pane with `pane process-info`:
     - **healthy**: a foreground `claude` argv contains `rec.marker` (e.g. `--name explore-0615d7`) → done (covers live handoff,
       where processes survive). Update agent meta.json pane/tab ids if they changed.
     - **native**: a `claude` argv with `--resume <sid>` but no marker (Herdr's plain relaunch) → relaunch.
     - **shell**: no foreground agent, pane at an idle shell prompt → relaunch.
       Prompt detection (`looks_like_prompt` in `herdr.py`, shared with `wait_shell_ready`): a last line ending with a known prompt
       character, starting with `➜`, `❯` or `λ`, containing `git:(` and ending with `)` or `✗` (oh-my-zsh robbyrussell), or matching
       the optional regex `HERDR_AGENT_PROMPT_RE`.
     - **working/blocked** (agent status) or anything else → leave pending; at the deadline log "left alone".
   - relaunch(rec, pane), records spaced ≥0.5 s:
     a. `tab create --workspace <pane.workspace_id> --cwd <rec.cwd> --label <rec.label> --env K=V ... --no-focus` (env = rec.env).
     b. close the old pane (whole tab if it has one pane, else just the pane) → kills a wrong native process and prevents a later
        native resume of the stale ref; never two processes on one session.
     c. kind spawn: recreate `rec.agent_dir` if missing (TMPDIR cleared by reboot), rewrite its settings.json with the current
        CLI_PATH Stop hook.
     d. `wait_shell_ready(new pane)` then `agent start <rec.name or claude-<sid[:6]>> --kind claude --pane <new> --timeout 60000 --
        --resume <sid> [--settings <agent_dir>/settings.json] <rec.args>`.
     e. success → update record (pane_id, tab_id, updated_at, restored_count+1) and agent meta.json (pane/tab, status `running`);
        `agent_not_ready`/blocked → leave the tab for the user, record status `blocked`, log the hint.
5. At the deadline: unmatched records get `unmatched_startups += 1` (pruned at 2). Summary to stdout (plugin log) and
   `<state>/restore.log` (+ `HERDR_PLUGIN_STATE_DIR/restore.log` when set). `--dry-run` prints the decisions only;
   `herdr-agent herdr status` prints records and their current match/classification.

Why it is safe against the attach race: pre-attach the old panes are either closed by us (if refs/ids are visible — S0
checks) or, if native resume already ran, its process is detected as **native** and replaced. Herdr clears a ref once a wrong
relaunch exits to the shell; the `pane_id`+cwd fallback still matches it.

---

## 8. Fake `herdr` contract (tests/fakes/herdr)

Python script, state in `$FAKE_HERDR_STATE` (JSON), every call appended to `state.calls`. Responses use the real envelope
`{"id": "...", "result": {...}}` and errors `{"error": {"code", "message"}}` with non-zero exit. Ids look like real Crockford
ids (`w1:t1`, `w1:p1A`, …) so code that formats ids is caught. Implements: `--version`, `integration status`, `tab create/get/close`,
`pane get/list/read/process-info/send-keys/close`, `agent start/get/list/prompt/send-keys/read`, `plugin link/unlink/list`,
`server reload-config`, `session list --json`. Knobs in state: `version`, `agent_start_error`, `start_blocked`, `shell_ready_after`,
`auto_result` (on `agent prompt`, the fake reads the pane's recorded `--settings`, runs its Stop hook command with
`{session_id, last_assistant_message: "RESULT: <prompt>", transcript_path}` in the tab env — exercises the real Stop hook),
`api_error_first_turn`, `panes[*].process_argv`, `panes[*].agent_session`. Sessions (0.2.1): `socket_path` is the fake's own
socket; a call whose `HERDR_SOCKET_PATH` names another socket is answered from `foreign_sessions[<socket>]`
(`{running, agents: [names], error?}`: `agent get/list`, `pane get`, `tab get`; `server_not_running` when absent or not
running) and recorded with a `socket` field; `session list` returns `sessions`. S1 copies real JSON shapes from read-only calls
(`herdr pane list`, `agent list`, `pane process-info`, `tab create` docs).

---

## 9. Test plan (unittest, `python -m unittest discover -s tests -v`)

- Isolation: every test gets temp HOME, XDG_*, TMPDIR, CLAUDE_CONFIG_DIR, HERDR_AGENTS_STATE_DIR, PATH = `tests/fakes:/usr/bin:/bin`,
  scrubbed `HERDR_*`/`CLAUDE_*`; the user's real files are never read.
- CLI: run happy path (stdout = result, tab closed, dir removed, record written then forgotten); spawn/wait/send/close; blocked
  (exit 3 + hint); untrusted cwd (exit 3, uses CLAUDE_CONFIG_DIR/.claude.json); depth limits; `--env` validation; API error →
  auto-continue → exit 7; gc dry-run; `path`/`version --json`.
- Roles: argv for explore/plan/--read-only/--agent; user `--permission-mode` after `--` wins; disallowed lists merged.
- Results: Stop hook writes all three files atomically; transcript fallback finds `<CLAUDE_CONFIG_DIR>/projects/*/<sid>.jsonl`
  (regression for the profile bug); synthetic non-error entries are not API errors.
- Hooks session-start: matrix {HERDR_ENV 0/1} × {depth 0/1} × {CLAUDE_ORCHESTRATOR on/off} × {sdk entrypoint} × {agent_id in
  payload} × {source startup/resume}; exact JSON shape; `{{HERDR_AGENT}}` substituted with CLI path; nothing printed when empty;
  CLAUDE_ENV_FILE export written once; garbage stdin → exit 0, no output; recording from fake process-info argv (needed / not needed
  / supersede by pane).
- Hooks pre-tool: Agent denied in Herdr depth 0 (reason contains CLI path, role, `--prompt-file` that exists with the prompt);
  allowed outside Herdr, with HERDR_AGENTS_REDIRECT=off, for passthrough types, at depth 1 without MAY_DELEGATE; Plan maps to
  `plan --delegate` only below max depth. Bash: allowed for our CLI (abs, `~`, symlink); denied-by-silence for other paths,
  `;`, `&&`, `|`, `$(`, redirections, `keys`, non-read-only role in plan mode; timing < 100 ms.
- Setup: setup twice → byte-identical settings; dry-run writes nothing; foreign hooks/perms preserved; moved CLI path replaces the
  old hook; uninstall leaves foreign entries and restores shape; bundle detection skips hook; bin clobber refusal and `--force`;
  config.toml fixtures (5 variants) incl. explicit false untouched; plugin copy has absolute python; `plugin link`/`reload-config`
  calls recorded by the fake; doctor JSON fields and exit codes (old herdr version → failure).
- Restore: scenarios on the fake — healthy (marker) → untouched; native argv → new tab + old pane closed + agent start args
  (`--resume sid --settings ... --name id ...`, env incl. CLAUDE_CONFIG_DIR); shell pane → relaunch; pane in multi-pane tab → only
  pane closed; no match until deadline → unmatched counter, pruned on 2nd; expired/missing transcript pruned; lock held → no-op;
  agent start blocked → record `blocked`, tab kept; reboot case (agent dir missing → recreated); config ensured + reload-config
  called once; `--dry-run` makes no mutating calls.
- Versions test; CI on ubuntu 3.10–3.13.

## 10. Manual E2E checklist (throwaway, never the user's default session)

Setup isolation: `HERDR_AGENTS_STATE_DIR`/`HERDR_AGENTS_DATA_DIR` in a scratch dir; install the Claude plugin via
`claude --plugin-dir <repo>` (no global install); the Herdr plugin link is global to the user → link, test, then
`herdr plugin unlink` (ask the user first; note it affects other sessions only at their next server start).
1. Restart test: `herdr --session t` → in a scratch repo already trusted, `herdr-agent spawn explore --model haiku --prompt "..."`
   and one main session started as `CLAUDE_CONFIG_DIR=<alt> claude --model sonnet --effort low` → `herdr-agent herdr status`
   shows both records → `herdr session stop t` → `herdr --session t` → within the grace period both panes run claude with the
   recorded argv (`herdr pane process-info`), env present (`echo $HERDR_AGENT_ID` in a split is not possible — check
   `herdr-agent wait <id>` returns a result written by the Stop hook), restore.log lists the actions, no duplicate claude per
   session (`ps`), plain sessions resumed natively and untouched.
2. Live handoff / second startup: run startup again (`herdr-agent herdr startup --dry-run`) → all records healthy, no changes.
3. Config: in the throwaway session's config path (`HERDR_CONFIG_PATH`) remove `[session]` → startup adds the key, reload-config ok;
   set `false` → left alone, doctor warns.
4. Plan mode: scratch git repo, open `claude --plugin-dir <repo>` inside `herdr --session t`, enter plan mode, ask for a plan
   needing exploration → transcript shows Agent(Explore) denied by the hook, then Bash `herdr-agent run explore ...` without a
   permission prompt, an explore tab opens and closes, the plan file is written, ExitPlanMode works. Repeat outside Herdr → Agent
   tool used normally. Repeat with `HERDR_AGENTS_REDIRECT=off` → Agent tool used.
5. Read-only role: ask the explore agent (directly) to edit a file → it refuses / tool disabled.
6. Orchestrator: new session shows injected text; `CLAUDE_ORCHESTRATOR=off claude` → only the Herdr section; sub-agent tabs get
   no injection.
7. setup path: `npx skills add <local repo>`-style copy into a temp `CLAUDE_CONFIG_DIR`, `herdr-agent setup --dry-run`, `setup`,
   `doctor`, `setup` again (no change), `setup --uninstall`.

---

## 11. Implementation subtasks (ordered; disjoint files inside each wave)

| id | wave | deps | model/effort | files | content |
|---|---|---|---|---|---|
| S0 | 0 | – | sonnet medium | none in repo; findings → scratchpad `spike-herdr.md` | Spike on a throwaway `herdr --session spike` (ask user consent first; Herdr plugin link is global): (1) after `session stop`/start, do `pane list`/`agent list` show saved `agent_session` refs and the same pane ids **before** a client attaches? (2) does native resume skip a pane we closed / a pane already running a process? (3) does `agent start` work pre-attach? (4) does `[[startup]]` run on 0.9.3 and what env does it get? (5) option B: does a second `report-agent` source keep its resume argv while `herdr:claude` keeps reporting? (6) does `claude --agent Explore` exist; does PreToolUse `allow` skip the Bash prompt in plan mode? Result adjusts §7 constants only. |
| S1 | 0 | – | sonnet medium | `.claude-plugin/*`, `.gitignore`, `LICENSE`, `CHANGELOG.md`, `README.md` (skeleton), `.github/workflows/test.yml`, `skills/herdr-agent/bin/herdr-agent`, `lib/herdragent/__init__.py`, `core.py`, `tests/_base.py`, `tests/fakes/herdr`, `tests/fakes/claude`, `tests/test_fake_herdr.py`, `tests/test_versions.py` | `git init`, scaffold, core helpers, fake herdr per §8 (copy real JSON shapes via read-only herdr calls). |
| S2 | 1 | S1 | opus medium | `herdr.py`, `trust.py`, `results.py`, `waiting.py`, `spawn.py`, `roles.py`, `commands.py`, `cli.py`, `hooks/__init__.py`, `hooks/stop.py`, `tests/test_cli.py`, `tests/test_roles.py`, `tests/test_results.py`, `tests/fixtures/transcripts/*` | Port the 1096-line CLI + stop hook with the §3 changes; cli.py registers `hook`, `herdr`, `setup`, `doctor` routes that import modules lazily (S4/S5/S6 create them); calls `launches.record_spawn/forget/refresh_pointer` per the §3 API. |
| S3 | 1 | S1 | sonnet medium | `launches.py`, `tests/test_launches.py` | Record store + argv sanitizer + pointer, exactly the API in §3. |
| S4 | 1 | S1 | sonnet medium | `setup.py`, `herdrconfig.py`, `herdr-plugin/herdr-plugin.toml`, `herdr-plugin/startup.py`, `tests/test_setup.py`, `tests/fixtures/config-*.toml` | setup/doctor, config edit, plugin copy/link (§3, §6). Reuse agent-vault `setup.py` merge code and claude-profiles `_write_settings`/util. |
| S5a | 1 | S1 | opus medium | `skills/orchestrator/SKILL.md`, `skills/herdr-agent/SKILL.md`, `context.py` | Generic texts: orchestrator (strip vault/vloop/task-*, `{{HERDR_AGENT}}`), herdr-agent skill (roles, --agent, --read-only, plan mode, model/effort matrix, no hardcoded paths), Herdr section + plan-mode mapping builder. |
| S5 | 2 | S2, S3, S5a | opus medium | `hooks/common.py`, `hooks/session_start.py`, `hooks/pre_tool.py`, `hooks/hooks.json`, `tests/test_hooks_session_start.py`, `tests/test_hooks_pre_tool.py` | Hooks per §3/§4 incl. recorder and perf test. |
| S6 | 2 | S0, S2, S3, S4 (herdrconfig) | opus high | `restore.py`, `tests/test_restore.py` | Resume algorithm §7 (+ `herdr status`), adjusted by S0 findings. Disjoint from S5. |
| S7 | 3 | all | sonnet medium | `README.md`, `CHANGELOG.md` | Install paths (plugin marketplace; skills.sh + `herdr-agent setup`; Herdr plugin via `setup --only herdr` or `herdr plugin link`), env table, plan-mode behaviour, restore limits, uninstall. |
| S8 | 3 | all | sonnet medium | none (QA) | Full unittest run, `doctor` in isolation, manual E2E §10 with user consent; findings back to the orchestrator. |

Then the orchestrator runs `/verify-loop` on the repo.

---

## 12. Open risks

1. **Pre-attach visibility** (S0 #1): if refs/pane ids are invisible before a client attaches, restore depends on catching native
   relaunches; a wrong-profile native relaunch exits fast and Herdr clears the ref — mitigated by the pane_id+cwd fallback, but
   pane-id stability across restarts is unverified.
2. **Replacing a native relaunch** closes the pane; tab order/position changes (new tab appended) and any user split layout around
   it is lost for that pane. Accepted v1 limitation.
3. **PreToolUse `allow` in plan mode** and deny-reason compliance are behaviour of Claude Code, verified only manually (S0 #6, E2E 4).
   Fallback: classic allow rules via `setup --only perms`.
4. **Hook overhead**: a Python process on every Bash call (~30–60 ms). If too slow, switch pre-bash to a POSIX-sh prefilter that
   execs python only when the input contains `herdr-agent`.
5. **Auto-allow security**: strict shlex parse, realpath match and no metacharacters; any parse doubt → fall through to the normal
   permission flow. `keys` never auto-allowed.
6. **Main-session recording** relies on `pane process-info` argv (`ps` fallback); wrappers that exec `claude` with extra env other
   than CLAUDE_CONFIG_DIR are not reproduced.
7. **Plugin + setup double install** → hooks run twice (double injection). Doctor warns; setup skips `hook` inside a plugin bundle
   but cannot see a separately installed plugin reliably.
8. **Versioned plugin cache path**: a running session keeps the old CLI path after `/plugin update`; if Claude deletes the old cache,
   commands fail until the next session. Per-agent Stop hooks are rewritten on restore.
9. **Herdr version drift** (0.9.3 installed, docs 0.9.5): `[[startup]]`, `plugin link` exist in 0.9.3; `min_herdr_version 0.9.2`
   per decision — S0 confirms startup on 0.9.3.
10. **Orchestrator default-on** is opinionated for third-party users; README must state the opt-out prominently.
11. **Agent-tool consumers** in other harness pieces (e.g. skills that dispatch custom agents through the Agent tool) are redirected
    at depth 0 in Herdr; they must support herdr-agent (`--agent NAME`) or be listed in `HERDR_AGENTS_PASSTHROUGH`.
    `claude --agent <plugin:agent>` for namespaced plugin agents is unverified.
12. **Herdr plugin link is global** to the OS user, so E2E on this machine touches the user's real Herdr registration — requires
    explicit consent and unlink afterwards (decision 5: no migration).

---

## 13. T1 orchestrators (0.2.0, integration 3)

**Kinds** (`policy.py`). Orchestrator kinds: `triage`, `research`, `planner`, `design`, `critic`, `implementer`, `verify`,
`reproducer` (0.3.0), `test-strategy`, `test-review` (0.4.0), `review` (0.5.0, section 15). Leaf
kinds: `readonly`, `writer`, `worker`, `vault`, `verifier`. The keeper kind is named `vault` (vault-keeper/vault-reviewer and
`agent-vault:*` infer to it). `legacy` covers the pre-0.2.0 behaviour; `main` is only a parent value. `ALLOWED` maps a parent kind
to the kinds it may launch; leaf kinds launch nobody; `planner` may launch `research`, `design`, `critic`, `test-strategy`, `reproducer`, `vault`, `readonly`; `implementer` may launch `writer`, `reproducer`, `test-review`; `test-strategy` and `test-review` launch `readonly` and `vault`;
`verify` launches `verifier` and `vault`; `reproducer` launches `readonly`, `verifier` and `vault`. `check_spawn` refuses a forbidden launch with exit 2. Depth limits and `--delegate` still
govern `main`, `legacy` and `worker` parents.

**Interactive agents and `done`.** `--interactive` agents run as real sessions; the parent's `run`/`wait` returns only on a fresh
`done.json` (`{status, result_file, paths, at_ns, session_id}`; since 0.2.1 the full done record of section 14) written by
`herdr-agent done`. Statuses per kind come from
`policy.DONE_STATUSES`. Paths must be absolute and exist; a planner `approved` result and a verify `fixes_needed` result are
checked against `docs/TASKS-FORMAT.md`. Stdout is one JSON line `{status, result_file, paths}`, exit 0.

**Artifacts.** `.agent-session/<root_sid>/<slug>/` under the git toplevel (or cwd), excluded via `.git/info/exclude`. Priority:
`--artifacts-dir`, `--task SLUG`, inherited `HERDR_ARTIFACTS_DIR`, then the agent id for orchestrators/interactive agents.

**Focus and notifications.** `--focus auto` (default for interactive agents) focuses the agent's tab; focus returns to the parent
tab on close. A blocked or idle unfocused agent triggers one `herdr notification show` per episode.

**Write guard R8** (`pre-write`, matcher `Edit|Write|MultiEdit|NotebookEdit`). For orchestrator kinds only: allow when the realpath
is inside `HERDR_ARTIFACTS_DIR`, deny otherwise; fail closed on a missing or relative path, a bad payload, an exception, or an
artifacts dir without a `.agent-session` part. R8 itself covers only the file tools; writes through Bash and Monitor are
covered since 0.5.1 by the Bash guard below. The Implementer has a narrower Write scope: only `prompts/` and
`implementation-<n>.md` inside the artifacts directory (`policy.write_scope_allows`), so plan.md, fix-tasks and the other
artifacts are read-only for it. Since 0.2.1 no `--disallowedTools` list or agent definition names `MultiEdit`: Claude Code
has no such tool and warns "Deny rule MultiEdit matches no tool" in every tab; the hook matcher keeps it (a matcher on a
missing tool is silent).

**Bash guard** (`pre-bash`, matcher `^(Bash|Monitor)$`, module `hooks/bash_guard.py`, since 0.5.1). Applies to the kinds in
`policy.BASH_GUARDED_KINDS` (triage, research, planner, design, critic, implementer, test-strategy, test-review, review);
Verify, Reproducer, `legacy`, `main` and the leaf kinds (`readonly`, `writer`, `worker`, `vault`, `verifier`) are never
guarded. The hook parses the command (heredoc bodies removed, `$(`, backticks and process substitution denied, segments split
on `; & && | || |& ( )`) and allows only an allow-list: read-only commands, read-only git subcommands, test runners
(`python -m unittest|pytest`, `pytest`, `npm|pnpm|yarn|bun test`, `vitest`, `jest`, `go test`, `cargo test`, ...) without
snapshot-update or `--fix` flags, and the herdr-agent, agent-report and vault CLIs (`setup`, `review --out` outside the
artifacts dir and `gc --artifacts` without `--dry-run` are denied). Assigning protected env names (`HERDR_*`, `CLAUDE_*`,
`GIT_*`, `PATH`, `LD_*`, `DYLD_*`, ...) is denied. Redirect targets and `tee` arguments must be absolute and resolve inside
the artifacts dir (subject to the Implementer Write scope) or a temp root (`/tmp`, `/var/folders`, `$TMPDIR`), apart from
`/dev/null` and the standard device files. Anything the parser cannot read, an unknown variable in a command word or write
target, and any exception are denied (fail closed); the deny reason names the offending segment and tells the agent to
delegate file changes to a writer. Opt out with `HERDR_AGENTS_BASH_GUARD=off` (read from the session's start environment;
`HERDR_AGENTS=off` disables every hook).

**Plan approval.** When a parent receives `planner` + `approved`, it writes a marker (`plan-approvals/<sid>.json`, TTL 30 min).
`pre-exit-plan` consumes it once and answers `allow` with `updatedInput`, so ExitPlanMode skips the dialog.

**Cascade and orphans.** `close_tree(agent_id)` closes descendants (not the agent) deepest first via `parent_agent_id`; it runs when
an interactive agent dies, on `close`, and at session end. Every orchestrator spawn first closes orphans; `gc --orphans` and
`gc --artifacts` do it on demand.

**Agent definitions** live in `agents/*.md`, one per orchestrator kind, launched with `--agent herdr-agents:<name> --kind <kind>`.

**Reproducer** (kind `reproducer`, agent `reproducer-orchestrator`, role `reproduce`). Reproduces a reported bug and never fixes
it. Launched by `main`, `planner`, `research` and `implementer` (not by `triage`, `design`, `critic` or `verify`); it launches
`readonly` (code reading), `verifier` (running the repro; told never to modify tracked files and to report exact commands, exit
codes and output excerpts) and `vault`. Like the other orchestrators, the write guard limits its writes to `HERDR_ARTIFACTS_DIR`;
scratch tests go there too. Result: `reproduction/<slug>.md` (verdict, environment, steps, commands and observed output,
expected vs actual, a hypothesis of the cause, blockers). `done` statuses: `reproduced`, `not_reproduced`, `cannot_reproduce`
(blocked: no environment, data or access), with `--path reproduction=<file>`; no format check at `done`.

**Test Strategy** (kind `test-strategy`, agent `test-strategy-orchestrator`, role `test-strategy`, 0.4.0). Started by the
Planner at its discretion after the draft `plan.md` and before the Critic (skipped for docs-only, config-only or single-module
internal changes); not by `main`, like the Critic. It launches `readonly` and `vault`. It proposes a test only when the change
introduces or changes a contract between modules, packages, processes, services, CLIs/hooks or file formats (or a multi-part user
flow), a failure there would not be caught by either side's unit tests, and the infrastructure exists (or the user consents to
adding it); cheapest level first (contract < integration < e2e), never blanket coverage. Result: `test-strategy-<n>.md` with
`## Boundaries`, `## Proposed tasks` (`### S<n> <name>` blocks with the tasks-format fields plus `Level:`, `Covers:` and
`Why not unit:`), `## Not covered` and `## Notes for the plan`. The Planner owns `plan.md`: it renumbers `S<n>` to `T<n>` and
merges; the child never edits the plan. `done` statuses: `proposed` (at least one test task), `not_needed`, with
`--path test_strategy=<file>`; no format check.

**Test Review** (kind `test-review`, agent `test-review-orchestrator`, role `test-review`, 0.4.0). Started by the Implementer after
all tasks pass acceptance and before `implementation-<n>.md`, only when tests were added or modified and the edits change what is
tested (otherwise the Implementer records `skipped (no tests written)` or, since 0.7.0,
`skipped (test edits do not change what is tested)`; it also skips the review whenever it skips Verify, section 18). It is static only: it launches `readonly` and `vault`, runs nothing, and judges the tests,
not the production code. It blocks only with evidence: tautological assertions, the unit under test mocked, expectations copied
from current output that contradict the requirement, a required behaviour not verified, or a cross-boundary test that does not
cross its boundary. Overlap with agent-verify-loop: Test Review never reviews production-code correctness, style or performance
(the verify-loop reviewer's lane) and never runs tests (verify-qa's lane). Result: `test-review-<n>.md` with `## Traceability`,
`## Remarks` (`### TR<n> blocking | non-blocking - <name>`), from round 2 `## Previous remarks`, and `## Verdict`. `done`
statuses: `passed`, `issues_found`, with `--path test_review=<file>`; no format check. The Implementer loops review, fix, review for
at most 3 rounds per run, then asks the user (one more round, accept as is, or finish `failed`); `implementation-<n>.md` gains
`## Test review` and writer answers gain `## Tests`.

**Compat.** agent-verify-loop >= 0.5.0 and agent-vault >= 0.3.1 use `--kind` (`verifier`, `vault`); older versions run as `legacy`.

## 14. 0.2.1 fixes

**`worker` without `--kind` keeps 0.1.2 tools.** A role launched without `--kind` that infers to `worker` (any role that is not
read-only, vault, verifier, orchestrator or `--delegate`; e.g. `herdr-agent run claude`) gets no `--disallowedTools`, exactly
as in 0.1.2. Only an explicit `--kind worker` disables `Edit`, `Write` and `NotebookEdit` (escape: `HERDR_AGENTS_POLICY=legacy`).
The kind itself (allow-list, `HERDR_AGENT_KIND=worker`, depth rules) is unchanged. The orchestrator skill starts its ordinary
sub-agents with `--kind worker`, so in the orchestrator flow code still changes only through the Implementer.

**Session-scoped `list` and `gc`.** `spawn` records `herdr_socket` (realpath of `HERDR_SOCKET_PATH`, else the `default`
session's `socket_path` from `herdr session list --json`, else empty) and `root_session_id` in meta. `herdr.on_socket(path)`
runs the herdr calls of the current thread against another session (`HERDR_SOCKET_PATH` in the child env); `sessions.py` holds
the helpers. Only `server_not_running` from that socket means "the session is gone"; any other error keeps the agent.
- `gc`: agents of the current session (and old metas without `herdr_socket`) as before; an agent of another session is kept
  while that session runs (`keep <id> (herdr session <socket> is running)`) and treated as "tab gone" (still subject to
  `--older-than`) once its server is not running. An old meta gone from the current session is removed only when no other
  running session knows the agent; a failed query keeps it. `--close-idle` never touches another session.
- Orphan sweep (`gc --orphans`, every orchestrator spawn): only agents of the current session.
- `list`: the current session (old metas only while alive in it); `list --all` shows every meta with a `session` column and
  its live state queried in its own session (`stopped` when that server is not running).
With the current socket unknown, every agent counts as current (0.2.0 behaviour).

**Durable done record (schema 1).** `herdr-agent done` writes the same JSON object, atomically with mode 0644, to:
1. `<HERDR_AGENT_DIR>/done.json` (read by `wait`; removed when the parent closes the agent),
2. `<artifacts_dir>/done/<agent_id>.json` when the agent has an artifacts dir, i.e.
   `<git toplevel|cwd>/.agent-session/<root_session_id>/<task-slug>/done/<agent_id>.json`; it lives as long as the artifacts
   (`gc --artifacts` removes it with the session dir),
3. `<state_dir>/done/<root_session_id>/<agent_id>.json`, `state_dir` = `$HERDR_AGENTS_STATE_DIR` or
   `${XDG_STATE_HOME:-~/.local/state}/herdr-agents`: a discovery index by root session; `gc --artifacts` prunes session dirs
   older than `--older-than` (except the current root session).

Writes 2 and 3 are best-effort (logged on failure); `done` succeeds once `done.json` is written. Agent ids and root session ids
that are not path-safe (`[A-Za-z0-9][A-Za-z0-9._-]{0,127}`) skip the durable copies. Readers must ignore unknown keys.

```json
{
  "schema": 1,
  "agent_id": "planner-1a2b3c",
  "kind": "planner",
  "role": "planner",
  "agent": "herdr-agents:planner-orchestrator",
  "status": "approved",
  "result_file": "/abs/repo/.agent-session/<root>/<slug>/plan.md",
  "paths": {"plan": "/abs/.../plan.md", "mockups": "/abs/.../mockups"},
  "at_ns": 1764370000000000000,
  "session_id": "<agent's Claude session id>",
  "parent_session_id": "<spawning session id>",
  "root_session_id": "<depth-0 session id>",
  "parent_agent_id": null,
  "depth": 1,
  "cwd": "/abs/repo",
  "artifacts_dir": "/abs/repo/.agent-session/<root>/<slug>",
  "model": "opus",
  "effort": "high",
  "herdr_socket": "/Users/<u>/.config/herdr/herdr.sock"
}
```

`status` is the done status (meta's own status is still `working` at that moment). Empty values are `null`.

**Plan approval and the permission mode.** Claude Code restores the mode the session had right before plan mode, so a user who
cycled auto → default → accept edits → plan comes back in accept edits. 0.2.1 does not restore an earlier mode; the
plan-approved result (a `hint` line on stderr, a `hint` key with `--json`) and the orchestrator skill tell main to suggest
shift+tab when the user's earlier mode was lost.

## 15. Review orchestrator (0.5.0)

**Goal.** Let the user review the working-tree changes on a page that looks like a GitHub PR "Files changed" view, also from a
phone through Tailscale, and route the verdict back into the orchestrator flow. Integration stays 3.

**Kind and statuses** (`policy.py`). Kind `review`, agent `review-orchestrator`, interactive. `ALLOWED["review"]` = `readonly`,
`vault`; main may launch it. `DONE_STATUSES["review"]` = `approved`, `fixes_needed`, `needs_plan`, `cancelled`.
`artifacts.FORMAT_FOR[("review", "fixes_needed")]` = fix-tasks, so the result file is checked like Verify's. `review` is in
`ALLOWED_SUBCOMMANDS` of the pre-bash hook (not in plan mode) and in `setup.PERM_SUBCOMMANDS`.

**Flow.** Main starts Review on the user's request only. Review runs `review serve` in the background, `review url` in the
foreground, shows the URLs, and waits. After Submit it reads `review-<n>.json` and decides without asking: score <= 2 or a
request for another approach or architecture -> `needs_plan` (Planner with `review-<n>.md`); any change request ->
`fixes_needed` (`fix-tasks-<n>.md`, one task per comment or file, `Source finding: C<k>: ...`); otherwise `approved`; stop,
empty diff or git error -> `cancelled`. On `fixes_needed` main starts the Implementer, then Verify as a first check. After
`done_no_verify` Verify does not start (section 18). Review never edits code or starts the Implementer or Planner (the
allow-list forbids it).

**Package** `herdragent/review/`: `diff.py` (git diff of the working tree against the base, untracked files, rename and binary
handling), `store.py` (draft and result schemas, validation, excerpts, atomic 0600/0644 writes), `tailnet.py` (Tailscale Serve
and tailnet-IP exposure), `server.py` (stdlib `ThreadingHTTPServer`), `cli.py` (`review serve|url|stop`), `assets/` (vanilla JS,
hand-written GitHub-like CSS, vendored highlight.js 11.12.0 with its BSD-3 license and `vendor/VERSION`, `fixture.json` for the
`?fixture=1` demo mode that keeps comments in `localStorage`).

**CLI contract.** `review serve --repo ABS... [--base REF] --out ABS/review-<n>.json [--title T] [--expose auto|tailscale-serve|tailnet-ip|off]
[--port N] [--no-open] [--idle-timeout S]`. Stdout, one flushed line each: `review: ready`, `url: <local>`, `url: <tailnet>`, `warning: <text>`.
Exit 0 `review: submitted <out>`; 2 usage; 3 `review: git error: <msg>` or `review: empty diff` (`--out` not created); 4
`review: stopped <stop|signal|idle-timeout>`. SIGTERM, SIGINT, SIGHUP exit 4 and drop the Tailscale mapping. After Submit the
server answers the client, calls `shutdown()` from another thread and prints `review: submitted` after `serve_forever` returns.
`review-<n>.draft.json` (comments saved on every change, restored after a restart) and `review-<n>.server.json` (`pid`, `port`,
`token`, `urls`, `warnings`, `expose`, `tailscale_path`; later `stop_requested`, `exited: <reason>`) sit next to `--out`, mode 0600.
`review url --out ABS [--wait S]` (default 20 s) removes the race with the ready line: it waits for `.server.json` and prints the
same `url:`/`warning:` lines; exit 4 when the server already exited (`exited` stays in the file, so this returns quickly) or the wait
ran out. `review stop --out ABS` marks `stop_requested`, verifies with `ps` that the pid is `review serve`, sends SIGTERM and exits 0
(`review: stop sent to pid <pid>`, or `review: not running...`); for a dead process it removes the mapping itself.
Env: `HERDR_REVIEW_EXPOSE` (default `auto`), `HERDR_REVIEW_IDLE_TIMEOUT` (default 86400), `HERDR_REVIEW_TAILSCALE` (binary; empty =
do not look for Tailscale).

**HTTP API** under `/herdr-review/<token>/`: `GET /` (page), `/assets/*`, `/api/review` (files, repos, restored draft),
`/api/filediff`, `/api/file`; `PUT /api/draft`; `POST /api/submit` (`verdict` approve|comment|request_changes, `score` 1-5, `body`;
a comment or request_changes review needs a summary or a comment; a second submit gets 409). Bodies are limited to 2 MiB, files to
20 MiB (413). `review-<n>.json` (schema 1) holds title, `submitted_at`, `verdict`, `score`, `body`, `repos` (`name`, `path`,
`base_ref`, `base_sha`), `files` and `comments` (`id`, `repo`, `path`, `side` old|new|file, `line`, `start_line`, `body`,
`excerpt` of diff lines, timestamps).

**Exposure** (`tailnet.py`). `auto`: `tailscale serve --bg --set-path /herdr-review/<token> http://127.0.0.1:<port>/herdr-review/<token>`
when Tailscale runs, giving `https://<MagicDNS>/herdr-review/<token>/` beside the Herdr web UI root mapping. `tailnet-ip`: a second
listener on the tailnet IPv4 address. A failed `serve` falls back to `tailnet-ip`, a missing Tailscale to `127.0.0.1` only, each with
a `warning:`. Only the exact `--set-path /herdr-review/<token> off` removal is ever issued (never `off` without `--set-path`, never
`--yes` or `reset`, which would break the Herdr web UI mapping). Stale `/herdr-review/` mappings whose proxy port no longer listens are
removed on start. Busy-config errors are retried 3 times.

**Security model.** Loopback bind, random token in the path (constant-time compare, 404 otherwise), `Host` must be a name the server
knows (403), `Origin` of writes must match (403), headers `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
`X-Frame-Options: DENY`; no CSP. No login: any tailnet device that knows the URL can submit. Accepted for a personal tailnet.

**Risks.** A mapping survives SIGKILL or a reboot (cleanup on start, `review stop`, manual command in the README). A wrong Tailscale
command could break the Herdr web UI (guarded as above, tested on a fake `tests/fakes/tailscale`). Pixel-level GitHub parity and
browser behaviour are checked only by browser QA in Verify; there is no automated browser e2e.

**Lost prompt fix (D20, `spawn.py`).** `ensure_submitted` returns `submitted` or `undelivered`. After the Enter delays are used up
and the turn did not start, the input box is empty, the agent is idle (not blocked) and the transcript has no user record since
`last_prompt_at_ns`, it re-sends the prompt with `herdr agent prompt` (log `<id>: prompt was lost, re-sending (k/n)`) and repeats the
check, at most `HERDR_AGENT_RESEND_ATTEMPTS` times (default 2, `0` keeps the old behaviour). `send_prompt` then sets status `error`
(`prompt was not delivered`), returns exit 1 with the hint `re-send with herdr-agent send <id> --prompt-file <file>` (`<agent dir>/prompt.md`
for spawn, `undelivered-prompt.md` for a lost `send`/continue prompt) and keeps the tab. The fake herdr writes a user transcript record on
submit so the guard can be tested.

## 16. agent-worktree integration (0.5.2)

**Goal.** Child tabs of a session that works in an agent-worktree task start in the worktree, while `.agent-session/` artifacts stay
in the main checkout. Integration stays 3. herdr-agents only reads the agent-worktree state file; it imports none of its code.

**State** (`worktree.py`). `${AGENT_WORKTREE_STATE_DIR:-${XDG_STATE_HOME:-~/.local/state}/agent-worktree}/sessions/<root_sid>.json`
with `status: active` and `repos[]` (`main_root`, `worktree`, ...). A missing, unreadable, non-object, `finished` or malformed state
means "no task". The root session id must match the artifacts id pattern (no path separators).

**`main_root_of(path)`.** For a non-existent path the nearest existing directory is used; `~` is expanded and every result is a realpath.
`git rev-parse --show-toplevel --git-dir --git-common-dir` runs there; outside git the result is `None`. When `git-dir` equals
`git-common-dir` (a main checkout, a submodule or a `--separate-git-dir` repo) the result is the toplevel. Otherwise the checkout is a
linked worktree and the result is the first non-bare `worktree` entry of `git worktree list --porcelain`, falling back to
`dirname(common-dir)` when its basename is `.git`, else the toplevel.

**`redirect(cwd, root_sid)`.** Returns the matching path inside the worktree when the realpath of cwd is under the `main_root` of an
active repo with an existing worktree, not under `main_root/.worktrees/` or `main_root/.git` (the longest matching `main_root` decides, as in agent-worktree), no path segment is `.agent-session` and `git check-ignore` does not ignore it.
Nested-repo check: the cwd belongs to a state entry only when `main_root_of(cwd)` equals the entry's `main_root`, or is the entry's
worktree or under it; a cwd inside an independent nested repo or a submodule under the main checkout is returned unchanged. `<wt>/<rel>` is used when that
directory exists, else `<wt>`. Any error returns cwd unchanged. `do_spawn` calls it after validating cwd and before the trust check
and `tab create --cwd`; `meta["cwd"]` is the redirected path, `meta["cwd_redirected_from"]` the requested one, and relative
`--artifacts-dir` values still resolve against the requested cwd.

**Artifacts.** `.agent-session/<root_sid>/<slug>/` under the git toplevel (or cwd), excluded via `.git/info/exclude`. Priority:
`--artifacts-dir`, `--task SLUG`, inherited `HERDR_ARTIFACTS_DIR`, then the agent id for orchestrators/interactive agents.

**Focus and notifications.** `--focus auto` (default for interactive agents) focuses the agent's tab; focus returns to the parent
tab on close. A blocked or idle unfocused agent triggers one `herdr notification show` per episode.

**Write guard R8** (`pre-write`, matcher `Edit|Write|MultiEdit|NotebookEdit`). For orchestrator kinds only: allow when the realpath
is inside `HERDR_ARTIFACTS_DIR`, deny otherwise; fail closed on a missing or relative path, a bad payload, an exception, or an
artifacts dir without a `.agent-session` part. R8 itself covers only the file tools; writes through Bash and Monitor are
covered since 0.5.1 by the Bash guard below. The Implementer has a narrower Write scope: only `prompts/` and
`implementation-<n>.md` inside the artifacts directory (`policy.write_scope_allows`), so plan.md, fix-tasks and the other
artifacts are read-only for it. Since 0.2.1 no `--disallowedTools` list or agent definition names `MultiEdit`: Claude Code
has no such tool and warns "Deny rule MultiEdit matches no tool" in every tab; the hook matcher keeps it (a matcher on a
missing tool is silent).

**Bash guard** (`pre-bash`, matcher `^(Bash|Monitor)$`, module `hooks/bash_guard.py`, since 0.5.1). Applies to the kinds in
`policy.BASH_GUARDED_KINDS` (triage, research, planner, design, critic, implementer, test-strategy, test-review, review);
Verify, Reproducer, `legacy`, `main` and the leaf kinds (`readonly`, `writer`, `worker`, `vault`, `verifier`) are never
guarded. The hook parses the command (heredoc bodies removed, `$(`, backticks and process substitution denied, segments split
on `; & && | || |& ( )`) and allows only an allow-list: read-only commands, read-only git subcommands, test runners
(`python -m unittest|pytest`, `pytest`, `npm|pnpm|yarn|bun test`, `vitest`, `jest`, `go test`, `cargo test`, ...) without
snapshot-update or `--fix` flags, and the herdr-agent, agent-report and vault CLIs (`setup`, `review --out` outside the
artifacts dir and `gc --artifacts` without `--dry-run` are denied). Assigning protected env names (`HERDR_*`, `CLAUDE_*`,
`GIT_*`, `PATH`, `LD_*`, `DYLD_*`, ...) is denied. Redirect targets and `tee` arguments must be absolute and resolve inside
the artifacts dir (subject to the Implementer Write scope) or a temp root (`/tmp`, `/var/folders`, `$TMPDIR`), apart from
`/dev/null` and the standard device files. Anything the parser cannot read, an unknown variable in a command word or write
target, and any exception are denied (fail closed); the deny reason names the offending segment and tells the agent to
delegate file changes to a writer. Opt out with `HERDR_AGENTS_BASH_GUARD=off` (read from the session's start environment;
`HERDR_AGENTS=off` disables every hook).

**Plan approval.** When a parent receives `planner` + `approved`, it writes a marker (`plan-approvals/<sid>.json`, TTL 30 min).
`pre-exit-plan` consumes it once and answers `allow` with `updatedInput`, so ExitPlanMode skips the dialog.

**Cascade and orphans.** `close_tree(agent_id)` closes descendants (not the agent) deepest first via `parent_agent_id`; it runs when
an interactive agent dies, on `close`, and at session end. Every orchestrator spawn first closes orphans; `gc --orphans` and
`gc --artifacts` do it on demand.

**Agent definitions** live in `agents/*.md`, one per orchestrator kind, launched with `--agent herdr-agents:<name> --kind <kind>`.

**Reproducer** (kind `reproducer`, agent `reproducer-orchestrator`, role `reproduce`). Reproduces a reported bug and never fixes
it. Launched by `main`, `planner`, `research` and `implementer` (not by `triage`, `design`, `critic` or `verify`); it launches
`readonly` (code reading), `verifier` (running the repro; told never to modify tracked files and to report exact commands, exit
codes and output excerpts) and `vault`. Like the other orchestrators, the write guard limits its writes to `HERDR_ARTIFACTS_DIR`;
scratch tests go there too. Result: `reproduction/<slug>.md` (verdict, environment, steps, commands and observed output,
expected vs actual, a hypothesis of the cause, blockers). `done` statuses: `reproduced`, `not_reproduced`, `cannot_reproduce`
(blocked: no environment, data or access), with `--path reproduction=<file>`; no format check at `done`.

**Test Strategy** (kind `test-strategy`, agent `test-strategy-orchestrator`, role `test-strategy`, 0.4.0). Started by the
Planner at its discretion after the draft `plan.md` and before the Critic (skipped for docs-only, config-only or single-module
internal changes); not by `main`, like the Critic. It launches `readonly` and `vault`. It proposes a test only when the change
introduces or changes a contract between modules, packages, processes, services, CLIs/hooks or file formats (or a multi-part user
flow), a failure there would not be caught by either side's unit tests, and the infrastructure exists (or the user consents to
adding it); cheapest level first (contract < integration < e2e), never blanket coverage. Result: `test-strategy-<n>.md` with
`## Boundaries`, `## Proposed tasks` (`### S<n> <name>` blocks with the tasks-format fields plus `Level:`, `Covers:` and
`Why not unit:`), `## Not covered` and `## Notes for the plan`. The Planner owns `plan.md`: it renumbers `S<n>` to `T<n>` and
merges; the child never edits the plan. `done` statuses: `proposed` (at least one test task), `not_needed`, with
`--path test_strategy=<file>`; no format check.

**Test Review** (kind `test-review`, agent `test-review-orchestrator`, role `test-review`, 0.4.0). Started by the Implementer after
all tasks pass acceptance and before `implementation-<n>.md`, only when tests were added or modified and the edits change what is
tested (otherwise the Implementer records `skipped (no tests written)` or, since 0.7.0,
`skipped (test edits do not change what is tested)`; it also skips the review whenever it skips Verify, section 18). It is static only: it launches `readonly` and `vault`, runs nothing, and judges the tests,
not the production code. It blocks only with evidence: tautological assertions, the unit under test mocked, expectations copied
from current output that contradict the requirement, a required behaviour not verified, or a cross-boundary test that does not
cross its boundary. Overlap with agent-verify-loop: Test Review never reviews production-code correctness, style or performance
(the verify-loop reviewer's lane) and never runs tests (verify-qa's lane). Result: `test-review-<n>.md` with `## Traceability`,
`## Remarks` (`### TR<n> blocking | non-blocking - <name>`), from round 2 `## Previous remarks`, and `## Verdict`. `done`
statuses: `passed`, `issues_found`, with `--path test_review=<file>`; no format check. The Implementer loops review, fix, review for
at most 3 rounds per run, then asks the user (one more round, accept as is, or finish `failed`); `implementation-<n>.md` gains
`## Test review` and writer answers gain `## Tests`.

**Compat.** agent-verify-loop >= 0.5.0 and agent-vault >= 0.3.1 use `--kind` (`verifier`, `vault`); older versions run as `legacy`.

## 14. 0.2.1 fixes

**`worker` without `--kind` keeps 0.1.2 tools.** A role launched without `--kind` that infers to `worker` (any role that is not
read-only, vault, verifier, orchestrator or `--delegate`; e.g. `herdr-agent run claude`) gets no `--disallowedTools`, exactly
as in 0.1.2. Only an explicit `--kind worker` disables `Edit`, `Write` and `NotebookEdit` (escape: `HERDR_AGENTS_POLICY=legacy`).
The kind itself (allow-list, `HERDR_AGENT_KIND=worker`, depth rules) is unchanged. The orchestrator skill starts its ordinary
sub-agents with `--kind worker`, so in the orchestrator flow code still changes only through the Implementer.

**Session-scoped `list` and `gc`.** `spawn` records `herdr_socket` (realpath of `HERDR_SOCKET_PATH`, else the `default`
session's `socket_path` from `herdr session list --json`, else empty) and `root_session_id` in meta. `herdr.on_socket(path)`
runs the herdr calls of the current thread against another session (`HERDR_SOCKET_PATH` in the child env); `sessions.py` holds
the helpers. Only `server_not_running` from that socket means "the session is gone"; any other error keeps the agent.
- `gc`: agents of the current session (and old metas without `herdr_socket`) as before; an agent of another session is kept
  while that session runs (`keep <id> (herdr session <socket> is running)`) and treated as "tab gone" (still subject to
  `--older-than`) once its server is not running. An old meta gone from the current session is removed only when no other
  running session knows the agent; a failed query keeps it. `--close-idle` never touches another session.
- Orphan sweep (`gc --orphans`, every orchestrator spawn): only agents of the current session.
- `list`: the current session (old metas only while alive in it); `list --all` shows every meta with a `session` column and
  its live state queried in its own session (`stopped` when that server is not running).
With the current socket unknown, every agent counts as current (0.2.0 behaviour).

**Durable done record (schema 1).** `herdr-agent done` writes the same JSON object, atomically with mode 0644, to:
1. `<HERDR_AGENT_DIR>/done.json` (read by `wait`; removed when the parent closes the agent),
2. `<artifacts_dir>/done/<agent_id>.json` when the agent has an artifacts dir, i.e.
   `<git toplevel|cwd>/.agent-session/<root_session_id>/<task-slug>/done/<agent_id>.json`; it lives as long as the artifacts
   (`gc --artifacts` removes it with the session dir),
3. `<state_dir>/done/<root_session_id>/<agent_id>.json`, `state_dir` = `$HERDR_AGENTS_STATE_DIR` or
   `${XDG_STATE_HOME:-~/.local/state}/herdr-agents`: a discovery index by root session; `gc --artifacts` prunes session dirs
   older than `--older-than` (except the current root session).

Writes 2 and 3 are best-effort (logged on failure); `done` succeeds once `done.json` is written. Agent ids and root session ids
that are not path-safe (`[A-Za-z0-9][A-Za-z0-9._-]{0,127}`) skip the durable copies. Readers must ignore unknown keys.

```json
{
  "schema": 1,
  "agent_id": "planner-1a2b3c",
  "kind": "planner",
  "role": "planner",
  "agent": "herdr-agents:planner-orchestrator",
  "status": "approved",
  "result_file": "/abs/repo/.agent-session/<root>/<slug>/plan.md",
  "paths": {"plan": "/abs/.../plan.md", "mockups": "/abs/.../mockups"},
  "at_ns": 1764370000000000000,
  "session_id": "<agent's Claude session id>",
  "parent_session_id": "<spawning session id>",
  "root_session_id": "<depth-0 session id>",
  "parent_agent_id": null,
  "depth": 1,
  "cwd": "/abs/repo",
  "artifacts_dir": "/abs/repo/.agent-session/<root>/<slug>",
  "model": "opus",
  "effort": "high",
  "herdr_socket": "/Users/<u>/.config/herdr/herdr.sock"
}
```

`status` is the done status (meta's own status is still `working` at that moment). Empty values are `null`.

**Plan approval and the permission mode.** Claude Code restores the mode the session had right before plan mode, so a user who
cycled auto → default → accept edits → plan comes back in accept edits. 0.2.1 does not restore an earlier mode; the
plan-approved result (a `hint` line on stderr, a `hint` key with `--json`) and the orchestrator skill tell main to suggest
shift+tab when the user's earlier mode was lost.

## 15. Review orchestrator (0.5.0)

**Goal.** Let the user review the working-tree changes on a page that looks like a GitHub PR "Files changed" view, also from a
phone through Tailscale, and route the verdict back into the orchestrator flow. Integration stays 3.

**Kind and statuses** (`policy.py`). Kind `review`, agent `review-orchestrator`, interactive. `ALLOWED["review"]` = `readonly`,
`vault`; main may launch it. `DONE_STATUSES["review"]` = `approved`, `fixes_needed`, `needs_plan`, `cancelled`.
`artifacts.FORMAT_FOR[("review", "fixes_needed")]` = fix-tasks, so the result file is checked like Verify's. `review` is in
`ALLOWED_SUBCOMMANDS` of the pre-bash hook (not in plan mode) and in `setup.PERM_SUBCOMMANDS`.

**Flow.** Main starts Review on the user's request only. Review runs `review serve` in the background, `review url` in the
foreground, shows the URLs, and waits. After Submit it reads `review-<n>.json` and decides without asking: score <= 2 or a
request for another approach or architecture -> `needs_plan` (Planner with `review-<n>.md`); any change request ->
`fixes_needed` (`fix-tasks-<n>.md`, one task per comment or file, `Source finding: C<k>: ...`); otherwise `approved`; stop,
empty diff or git error -> `cancelled`. On `fixes_needed` main starts the Implementer, then Verify as a first check. After
`done_no_verify` Verify does not start (section 18). Review never edits code or starts the Implementer or Planner (the
allow-list forbids it).

**Package** `herdragent/review/`: `diff.py` (git diff of the working tree against the base, untracked files, rename and binary
handling), `store.py` (draft and result schemas, validation, excerpts, atomic 0600/0644 writes), `tailnet.py` (Tailscale Serve
and tailnet-IP exposure), `server.py` (stdlib `ThreadingHTTPServer`), `cli.py` (`review serve|url|stop`), `assets/` (vanilla JS,
hand-written GitHub-like CSS, vendored highlight.js 11.12.0 with its BSD-3 license and `vendor/VERSION`, `fixture.json` for the
`?fixture=1` demo mode that keeps comments in `localStorage`).

**CLI contract.** `review serve --repo ABS... [--base REF] --out ABS/review-<n>.json [--title T] [--expose auto|tailscale-serve|tailnet-ip|off]
[--port N] [--no-open] [--idle-timeout S]`. Stdout, one flushed line each: `review: ready`, `url: <local>`, `url: <tailnet>`, `warning: <text>`.
Exit 0 `review: submitted <out>`; 2 usage; 3 `review: git error: <msg>` or `review: empty diff` (`--out` not created); 4
`review: stopped <stop|signal|idle-timeout>`. SIGTERM, SIGINT, SIGHUP exit 4 and drop the Tailscale mapping. After Submit the
server answers the client, calls `shutdown()` from another thread and prints `review: submitted` after `serve_forever` returns.
`review-<n>.draft.json` (comments saved on every change, restored after a restart) and `review-<n>.server.json` (`pid`, `port`,
`token`, `urls`, `warnings`, `expose`, `tailscale_path`; later `stop_requested`, `exited: <reason>`) sit next to `--out`, mode 0600.
`review url --out ABS [--wait S]` (default 20 s) removes the race with the ready line: it waits for `.server.json` and prints the
same `url:`/`warning:` lines; exit 4 when the server already exited (`exited` stays in the file, so this returns quickly) or the wait
ran out. `review stop --out ABS` marks `stop_requested`, verifies with `ps` that the pid is `review serve`, sends SIGTERM and exits 0
(`review: stop sent to pid <pid>`, or `review: not running...`); for a dead process it removes the mapping itself.
Env: `HERDR_REVIEW_EXPOSE` (default `auto`), `HERDR_REVIEW_IDLE_TIMEOUT` (default 86400), `HERDR_REVIEW_TAILSCALE` (binary; empty =
do not look for Tailscale).

**HTTP API** under `/herdr-review/<token>/`: `GET /` (page), `/assets/*`, `/api/review` (files, repos, restored draft),
`/api/filediff`, `/api/file`; `PUT /api/draft`; `POST /api/submit` (`verdict` approve|comment|request_changes, `score` 1-5, `body`;
a comment or request_changes review needs a summary or a comment; a second submit gets 409). Bodies are limited to 2 MiB, files to
20 MiB (413). `review-<n>.json` (schema 1) holds title, `submitted_at`, `verdict`, `score`, `body`, `repos` (`name`, `path`,
`base_ref`, `base_sha`), `files` and `comments` (`id`, `repo`, `path`, `side` old|new|file, `line`, `start_line`, `body`,
`excerpt` of diff lines, timestamps).

**Exposure** (`tailnet.py`). `auto`: `tailscale serve --bg --set-path /herdr-review/<token> http://127.0.0.1:<port>/herdr-review/<token>`
when Tailscale runs, giving `https://<MagicDNS>/herdr-review/<token>/` beside the Herdr web UI root mapping. `tailnet-ip`: a second
listener on the tailnet IPv4 address. A failed `serve` falls back to `tailnet-ip`, a missing Tailscale to `127.0.0.1` only, each with
a `warning:`. Only the exact `--set-path /herdr-review/<token> off` removal is ever issued (never `off` without `--set-path`, never
`--yes` or `reset`, which would break the Herdr web UI mapping). Stale `/herdr-review/` mappings whose proxy port no longer listens are
removed on start. Busy-config errors are retried 3 times.

**Security model.** Loopback bind, random token in the path (constant-time compare, 404 otherwise), `Host` must be a name the server
knows (403), `Origin` of writes must match (403), headers `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
`X-Frame-Options: DENY`; no CSP. No login: any tailnet device that knows the URL can submit. Accepted for a personal tailnet.

**Risks.** A mapping survives SIGKILL or a reboot (cleanup on start, `review stop`, manual command in the README). A wrong Tailscale
command could break the Herdr web UI (guarded as above, tested on a fake `tests/fakes/tailscale`). Pixel-level GitHub parity and
browser behaviour are checked only by browser QA in Verify; there is no automated browser e2e.

**Lost prompt fix (D20, `spawn.py`).** `ensure_submitted` returns `submitted` or `undelivered`. After the Enter delays are used up
and the turn did not start, the input box is empty, the agent is idle (not blocked) and the transcript has no user record since
`last_prompt_at_ns`, it re-sends the prompt with `herdr agent prompt` (log `<id>: prompt was lost, re-sending (k/n)`) and repeats the
check, at most `HERDR_AGENT_RESEND_ATTEMPTS` times (default 2, `0` keeps the old behaviour). `send_prompt` then sets status `error`
(`prompt was not delivered`), returns exit 1 with the hint `re-send with herdr-agent send <id> --prompt-file <file>` (`<agent dir>/prompt.md`
for spawn, `undelivered-prompt.md` for a lost `send`/continue prompt) and keeps the tab. The fake herdr writes a user transcript record on
submit so the guard can be tested.

## 16. agent-worktree integration (0.5.2)

**Goal.** Child tabs of a session that works in an agent-worktree task start in the worktree, while `.agent-session/` artifacts stay
in the main checkout. Integration stays 3. herdr-agents only reads the agent-worktree state file; it imports none of its code.

**State** (`worktree.py`). `${AGENT_WORKTREE_STATE_DIR:-${XDG_STATE_HOME:-~/.local/state}/agent-worktree}/sessions/<root_sid>.json`
with `status: active` and `repos[]` (`main_root`, `worktree`, ...). A missing, unreadable, non-object, `finished` or malformed state
means "no task". The root session id must match the artifacts id pattern (no path separators).

**`main_root_of(path)`.** Realpath of the first non-bare `worktree` entry of `git -C <nearest existing dir of path> worktree list --porcelain`; fallback
`dirname(--git-common-dir)` when its basename is `.git`; `None` outside git. A linked worktree is a checkout whose toplevel differs
from its main_root.

**`redirect(cwd, root_sid)`.** Returns the matching path inside the worktree when the realpath of cwd is under the `main_root` of an
active repo with an existing worktree, not under `main_root/.worktrees/` or `main_root/.git` (the longest matching `main_root` decides, as in agent-worktree; a nested
repo is not left alone), no path segment is `.agent-session` and `git check-ignore` does not ignore it. `<wt>/<rel>` is used when that
directory exists, else `<wt>`. Any error returns cwd unchanged. `do_spawn` calls it after validating cwd and before the trust check
and `tab create --cwd`; `meta["cwd"]` is the redirected path, `meta["cwd_redirected_from"]` the requested one, and relative
`--artifacts-dir` values still resolve against the requested cwd.

**Artifacts.** `artifacts.base_dir` returns `main_root_of(toplevel)`, so the `.agent-session/<root>/<task>` directory of a linked
worktree is the main checkout's (it is git-excluded there and survives removing the worktree).

**`list --json`.** Rows gain `cwd` (realpath of `meta.cwd` or `null`) and `root_session_id` (`null` when empty); corrupt rows get
`null` for both. The text output is unchanged.

**Bash guard.** `bash_guard.is_agent_worktree` accepts a resolved command only when its realpath is `AGENT_WORKTREE_CLI` (read from
the hook env, for tests) or `<config>/plugins/cache/agent-worktree/agent-worktree/<version>/skills/agent-worktree/bin/agent-worktree`
for `$HOME/.claude` or `CLAUDE_CONFIG_DIR`; a name suffix elsewhere does not count. Only `status` (`--json --session`), `map`
(`--json --session --path`) and `list` (`--json --all`) pass; every other subcommand or flag (`ensure`, `start`, `finish`, ...) is
denied.

## 17. agent-worktree auto modes and prompt delivery (0.6.0)

**Goal.** An agent-worktree task started in `auto` or `full-auto` mode runs with as few questions to the user as possible;
in `full-auto` the Planner approves its own plan. agent-worktree owns the mode (`autonomy` in its state file, the PreToolUse stop
list and the PermissionRequest hook, see its README, section "Autonomy modes"); herdr-agents only reads the mode and adapts the
orchestrators. Integration stays 3.

**Reading the mode** (`worktree.task_autonomy(root_sid, env=None)`). Through `load_state`: a missing, corrupt, non-`active` state,
an invalid sid or an unknown value is `interactive`; a lazy task with `repos: []` is a valid active task. The root is
`HERDR_ROOT_SESSION_ID`, then the hook payload's `session_id`, then `CLAUDE_CODE_SESSION_ID` (`autonomy.root_session`).

**`autonomy.py`.** `may_ask(kind, mode)` is the table of who may call AskUserQuestion:

| mode | may ask |
|---|---|
| `interactive` | everyone |
| `auto` | triage, research, reproducer, planner, design, verify, review, main |
| `full-auto` | triage, research, reproducer, planner, review, main |

`kind_rules(kind, mode)` returns the English rules of one kind, first line `Task autonomy (<mode>)`, or `""` for `interactive`:
triage, research and reproducer ask only about an unclear task (reproducer: `cannot_reproduce` after the attempt limit); the planner
decides Design and Test Strategy itself and in `full-auto` runs the Critic (unless docs/config only), fixes every blocking remark and
finishes `approved` with `Approved by: planner (full-auto)` as the first line of `## Context`; design approves its own mockups in
`full-auto`; verify runs `vloop begin` without `--max-failed` (cap 5), fixes blocking plus cheap in-scope minor findings, takes the
browser QA consent from vloop, and at the cap asks (`auto`) or accepts the change as UNVERIFIED (`full-auto`); the implementer
never asks (3 test-review rounds → `failed` or accept, bigger than expected → `needs_plan`, unclear request → simplest reading
as an assumption); critic, test-strategy and test-review decide ambiguities themselves; review is unchanged; main runs the whole
chain and ends with a **Needs you** summary. Kinds that may not ask get the exit 3 default: say which tab waits, list it under
Needs you, `wait` again; main keeps this "Needs you" exit-3 line in auto modes too (a dialog or trust prompt in a child tab
is always the user's). The agent files' `## Task autonomy` sections and the orchestrator skill's `## Auto modes` section say
the same and defer to the block; in `interactive` their asking steps are unchanged.

**Context.** `context.kind_context` and `context.build_context` take `autonomy=` and append `kind_rules` when it is not
`interactive`; for main the block goes after `fit_budget`, so the 8000-character budget never cuts it. `session_start.inject`
reads the mode for both. Without a state or in `interactive` the context is byte-for-byte the 0.5.3 one.

**`pre-ask` hook.** PreToolUse `^AskUserQuestion$` → `herdr-agent hook pre-ask` (timeout 5), in `hooks/hooks.json` and at the end
of `setup.HOOKS`. For an orchestrator kind that `may_ask` refuses it emits the `pre_tool` deny with `auto mode: decide yourself (see
the Task autonomy block for the default) and record it with agent-report note decision`. Main (no kind), allowed kinds,
`interactive` and any error reading the state stay silent. The gate is fail-open: it also stays silent when `HERDR_AGENT_KIND`
is empty or the state read fails. It is a convenience that keeps forbidden kinds from asking, not a security boundary or access control.

**agent-report guard fix** (`bash_guard.is_agent_report`). The resolved command is compared with
`realpath(<config>/plugins/cache/agent-report)` and `realpath(<config>/plugins/marketplaces/agent-report)` instead of the
realpath of `<config>` joined with the rest, so a `plugins` directory that is a symlink no longer denies `agent-report note`.

**Prompt delivery** (`spawn.py`, after a Test Strategy tab sat with an empty input box: after the SessionStart hooks herdr reported
`done`, which `turn_started` took as a started turn).
- Positive signals only: a `type: user` entry (not `isMeta`) or a `queue-operation` enqueue/dequeue in the transcript after
  `last_prompt_at_ns`, or a `result.json`/`result.md` newer than it. A herdr status alone proves nothing.
- `idle` and `done` mean "ready for input", `unknown` too once every submit delay has passed; any other status without a signal
  only means waiting until the deadline. The same rule holds in `turn_started`, `press_enter_until_started`, `prompt_lost` and the
  watchdog. Enter is pressed only when the box still holds the prompt; a re-send only when it is empty; `blocked` gets neither.
- `send_prompt` saves every prompt (`spawn`, `send`, automatic `continue`) as `<agent dir>/last-prompt.md` and records
  `meta["last_prompt_path"]`; `ensure_submitted` and the watchdog re-send that prompt. `prompt.md` and `undelivered-prompt.md` are
  unchanged.
- Watchdog in `waiting.wait_interactive`: `HERDR_AGENT_PROMPT_WATCHDOG_S` (default 60) seconds after the last prompt, when the agent
  is ready for input, its box is empty and no signal exists, it re-sends the last prompt once per prompt
  (`meta["watchdog_resent_at_ns"]`, log `prompt was lost after start, re-sending`); when that does not start a turn either,
  `notify_waiting` tells the user.

**Tests.** `test_autonomy.py` (`task_autonomy` states, the whole `may_ask` table), `test_context.py` (blocks with and without a
mode, the main block outside the budget), `test_hooks_pre_tool.py` (`pre-ask` deny and silence), `test_hooks_session_start.py`,
`test_bash_guard.py` (symlinked `plugins`), `test_submit.py` and `test_wait.py` (the `done`-after-start incident, a normal start,
`queue-operation`, the watchdog re-sending the last prompt, `blocked`), `test_agent_definitions.py` (a `## Task autonomy` section in
every orchestrator file).

## 18. Implementer decides on Test Review and Verify (0.7.0)

**Goal.** A change that cannot affect the solution (documentation, a version bump) should start neither the Test Review nor the
verify loop. An agent decides this, not a command or script. Integration stays 3.

**Decisions.** After all tasks pass acceptance and before the Test Review, the Implementer reads `git status` and `git diff` of
every changed repo and the untracked files, not the writers' reports. The default is to run both, and any doubt means run.

- Verify may be skipped only when every change is documentation (README, `docs/`, CHANGELOG, LICENSE), the project's own version
  number (manifests, version constants, its own lockfile entries, tests that assert it) or another very small edit that cannot
  change what the solution does. It is always required for program logic, dependencies, `scripts`, `exports`, configuration, CI,
  build files, database migrations, behaviour Markdown (`agents/`, `skills/`, `prompts/`), a `fix-tasks-<n>.md` input from Verify
  (its loop is still open), an unfinished task or doubt.
- Test Review is required when tests were written and may be skipped when the test edits do not change what is tested. It is
  independent of Verify, but a skipped Verify skips it too.

Both decisions apply in auto modes. `implementation-<n>.md` records them with a reason (`## Test review`, `## Verification`).

**Status and routing.** `DONE_STATUSES["implementer"]` = `done`, `done_no_verify`, `needs_plan`, `failed`. `done` means Verify is
required. On `done_no_verify` main tells the user and does not start Verify, also after Review fixes; if the Stop gate then reports
the changes as unverified, main runs the skip command the gate prints with the reason "implementer: small change, no
verification needed". The gate itself is unchanged. When an earlier Implementer run with another status has no Verify result
`passed` or `declined` yet, main starts Verify instead, with both reports and any previous `verify-<n>.md`.

**Verify with no loop.** When `vloop begin` prints `SKIP` or `NOTHING` for a repo, Verify records the line under `## Runs` of
`verify-<n>.md` and goes on with the other repos. When no repo has a loop, it finishes with `passed` at once, without baseline,
brief or retro.

## 19. HTML twins of Markdown reports (0.8.0)

**Goal.** Every report an agent writes for the user is also a page that reads well on a desktop and a phone, at no token
cost. Integration stays 3.

**Modules** (`herdragent/render/`): `markdown.py` (`convert`, on the vendored mistune 3.4.0 in `vendor/`), `highlight.py`
(server-side `tk-*` spans), `page.py` with `assets/` (one self-contained page with a hashed CSP), `twins.py` (which files,
freshness, writing), `cli.py` (`herdr-agent render`); `hooks/post_write.py` is the hook.

**Decisions.**

- `.md` stays the source; agents and the `done` format check read only it.
- No JavaScript is needed to read the page: the Herdr web UI shows HTML in a sandboxed frame with scripts off. So
  highlighting is done in Python, and the script only remembers the theme.
- `is_report`: `.md` under `.agent-session/<sid>/`, in the session folder, `<slug>/`, `<slug>/research/` or
  `<slug>/reproduction/`; never `prompts/`, dot components or (outside the last two) brief and prompt files.
- Freshness is the source's sha256 plus the template version, stored in `<meta>`, not the mtime. An `.html` without the
  `herdr-agents render` generator tag is never overwritten.
- `post-write` (PostToolUse `^(Edit|Write|MultiEdit)$`, timeout 10) reads `tool_response.filePath`, else
  `tool_input.file_path`; it prints `additionalContext` with the page's path only when the page is new.
- `done` calls `render_missing` on the artifacts directory before writing `done.json`; the result JSON of
  `run`/`wait`/`send` gets `html_file` when the twin is fresh. `done.json` is unchanged.
- A failure never blocks an agent: the hook exits 0, `done` and the summary only log. `HERDR_AGENTS_HTML=off` turns off
  all three; `render` still works. The hook also follows `HERDR_AGENTS=off`.
- The Bash guard denies `render` (and `setup`) also behind an empty variable word.
- Raw HTML in Markdown is shown as text except `<br>`; extra table cells are joined into the last one.
- Only `http`, `https`, `mailto`, relative and `#` addresses become links: report text is not trusted. The address is
  decoded once and exactly the checked string is written; one that reveals another scheme when decoded further is
  refused. A refused link or image shows its text and address (once when they are equal), so nothing is lost.
- Only complete known entities (`&amp;`, `&copy;`, `&#169;`) are decoded, so `&timestamp` in a URL or log stays as
  written.
- A reference definition that nothing uses (`[R1]: fixed`) is shown at its place, because reports write such lines as
  text; a used one is hidden, as in standard Markdown.
- A paragraph line that starts with a label (a capital letter, up to 40 characters without a period, a colon and a
  space; `Retro:`, `**Went well:**`) starts a new line, so field lists stay readable; other wrapped lines stay joined.
- `img-src 'self' data: file:`: local images load from disk and over http; remote images are links, so opening a report
  requests nothing from other hosts.
- Sticky header: `scroll-padding-top` on `html`, cancelled by a negative `scroll-margin-top` on the header's controls,
  so the contents highlight marks the clicked section and focus in the header does not scroll the page.
- agent-verify-loop calls `herdr-agent render --title <t> --project <p> <path>` for its retro summary and reads the page
  path from the last stdout line (`tests/test_render_cli_contract.py`).
