# Tasks format: `plan.md` and `fix-tasks-<n>.md`

The orchestrators (Planner, Verify, Review, Implementer) pass work to each other as Markdown files in one
unified format. Planner writes `plan.md`, Verify or Review writes `fix-tasks-<n>.md`, Implementer reads either one.
The parent only receives the file's path, never its contents.

`herdr-agent done` checks the format before it accepts these results:

| kind | status | format checked |
|---|---|---|
| `planner` | `approved` | plan |
| `verify` | `fixes_needed` | fix-tasks |
| `review` | `fixes_needed` | fix-tasks |

Every other kind and status is accepted without a format check. The check lives in
`herdragent/artifacts.py` (`validate_file(path, fmt)`, `format_for(kind, status)`); it returns the list
of problems, and an empty list means the file is valid.

## Where the files live

```
<git toplevel or cwd>/.agent-session/<root_session_id>/<task-slug>/
  triage.md
  research/<id>.md
  plan.md
  mockups/
  test-strategy-<n>.md
  critic-<n>.md
  implementation-<n>.md
  test-review-<n>.md
  verify-<n>.md
  review-<n>.md
  review-<n>.json
  fix-tasks-<n>.md
```

- Tasks proposed in `test-strategy-<n>.md` are `S<n>` blocks with the same task fields; the Planner merges them into
  `plan.md` as `T<n>`.
- `review-<n>.md` is the Review orchestrator's report and `review-<n>.json` the raw result of the review page (written by
  `herdr-agent review serve`; verdict, score, body, comments with code excerpts). The Review orchestrator derives
  `fix-tasks-<n>.md` from the comments; each task has `Source finding: C<k>: <summary>` (or `summary: <text>` for a
  request that names no line).
- The `.md` reports here get an HTML page next to them (`plan.md` → `plan.html`), made automatically for the user; the
  format, `done` checks and agents use only the `.md`. `prompts/`, `mockups/` and brief or prompt files get none.
- `<root_session_id>` is `HERDR_ROOT_SESSION_ID` (the main session); `<task-slug>` is lowercase
  `[a-z0-9-]`, at most 60 characters.
- `.agent-session/` is appended once to `.git/info/exclude` (never to a tracked `.gitignore`), so nothing
  ends up in git.
- The task directory is passed to child tabs in `HERDR_ARTIFACTS_DIR`. Orchestrators write only inside it.
- The files survive the agent closing; `herdr-agent gc --artifacts --older-than H` removes old session
  directories.

## Structure

```markdown
# <Title>

## Context
What is asked and why; links to triage.md, research reports, the request.

## Decisions
| # | Decision | Why |
|---|---|---|

## Mockups
- /absolute/path/to/mockups/screen-1.html

## Tasks

### T1 <short name>
- **Repo:** /absolute/path/to/repo
- **Files:** path/a.py, path/b.py (new)
- **Depends on:** — | T2, T3
- **Model/effort:** sonnet medium
- **Steps:**
  1. ...
- **Acceptance:**
  - ...
- **Source finding:** <finding id and summary> (fix-tasks only)

## Verification
Tests and commands to run, manual checks.

## Risks
- ...

## Open questions
- ... (or "none")
```

## Mandatory parts

| part | plan | fix-tasks |
|---|---|---|
| `# <title>` (one H1) | required | required |
| `## Context` | required | required |
| `## Decisions` | required | optional |
| `## Mockups` | optional (required in practice when Design ran) | optional |
| `## Tasks` with at least one `### T<n>` | required | required |
| `## Verification` | required | required |
| `## Risks` | required | optional |
| `## Open questions` | optional | optional |

Each `### T<n>` task under `## Tasks` must have the fields `Repo`, `Files`, `Depends on`,
`Model/effort`, `Steps`, `Acceptance`; fix-tasks additionally need `Source finding`.

## Parsing rules

- Section names are matched case-insensitively, without the backticks; extra text after the name is not
  allowed (`## Tasks` is fine, `## Tasks (draft)` is not).
- A task heading is a level-3 heading under `## Tasks` that starts with `T<number>` (`### T1`,
  `### T2 Add the cache`).
- A field is a line `Name: value`, optionally as a list item and in bold: `- **Repo:** x`,
  `**Repo**: x` and `Repo: x` all count. A field's value may continue on the following lines.
- Headings inside fenced code blocks (```` ``` ```` or `~~~`) are ignored.
- Mockup paths and every other path in the file are absolute, each on its own line.
- Parallel tasks touch non-overlapping files; shared contracts (types, names, signatures) are written in
  `## Decisions` or in the first task so every writer gets them in advance.
- Writers never leave comments in code, except for a truly non-obvious "why".
