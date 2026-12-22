from . import policy

INTERACTIVE, AUTO, FULL_AUTO = "interactive", "auto", "full-auto"
MODES = (INTERACTIVE, AUTO, FULL_AUTO)

ASKERS = {
    AUTO: frozenset((policy.TRIAGE, policy.RESEARCH, policy.REPRODUCER, policy.PLANNER, policy.DESIGN,
                     policy.VERIFY, policy.REVIEW, policy.MAIN)),
    FULL_AUTO: frozenset((policy.TRIAGE, policy.RESEARCH, policy.REPRODUCER, policy.PLANNER, policy.REVIEW,
                          policy.MAIN)),
}

ASK_DENY_REASON = ("auto mode: decide yourself (see the Task autonomy block for the default) and record it with "
                   "agent-report note decision")


def normalize(mode):
    return mode if mode in MODES else INTERACTIVE


def may_ask(kind, mode):
    mode = normalize(mode)
    if mode == INTERACTIVE:
        return True
    return (kind or policy.MAIN) in ASKERS[mode]


def root_session(payload, env):
    payload = payload if isinstance(payload, dict) else {}
    for value in (env.get("HERDR_ROOT_SESSION_ID"), payload.get("session_id"), env.get("CLAUDE_CODE_SESSION_ID")):
        if isinstance(value, str) and value:
            return value
    return None


def current(payload, env):
    from .worktree import task_autonomy
    return task_autonomy(root_session(payload, env), env)


UNCLEAR_TASK = "- Ask the user (AskUserQuestion) only when the task itself is unclear; decide implementation details yourself."
NO_ASK = ("- Never call AskUserQuestion (a hook denies it). Decide yourself with the defaults below and record each "
          "non-obvious choice with `agent-report note decision` (an interpretation with `agent-report note assumption`).")
EXIT3 = ("- Exit 3 from a child (a dialog or a folder-trust refusal needs the user): do not ask; say in plain text "
         "which tab waits for the user, add it to the Needs you list of your {target}, and run `wait <id>` again.")
AMBIGUOUS = ("- An ambiguous requirement: take the simplest compatible reading and record it with "
             "`agent-report note assumption`.")
NO_PROPOSALS = ("- Never accept vault or retro proposals and never change harness files (CLAUDE.md, skills, agents, "
                "hooks, settings); list them in your report.")


def _planner(mode):
    lines = [UNCLEAR_TASK,
             "- Decide yourself whether Design and Test Strategy are needed; never ask \"if unsure\"."]
    if mode == AUTO:
        lines.append("- The user still approves the plan in your tab as usual.")
    else:
        lines += [
            "- The Critic is mandatory unless the change touches only documentation or configuration. Fix every "
            "blocking remark.",
            "- Then print the plan.md path and a short summary in your tab and finish at once with `done --status "
            "approved`; the first line of `## Context` must be `Approved by: planner (full-auto)`.",
            "- A plan that needs a guardrail deviation or a new ADR takes a compatible option; ask the user only "
            "when there is none. ADR and convention proposals go to `## Open questions` and are not accepted.",
        ]
    return lines


def _design(mode):
    if mode == AUTO:
        return ["- The user approves the mockups as usual; decide every other design question yourself."]
    return [NO_ASK,
            "- Approve the mockups yourself: after a self-check with a read-only agent finish with `done --status "
            "approved`."]


def _verify(mode):
    lines = [] if mode == AUTO else [NO_ASK]
    lines += [
        "- Run `vloop begin` without `--max-failed` (the cap is 5 failed attempts).",
        "- Fix tasks take every blocking finding plus the minor findings and suggestions that are cheap and inside "
        "the task; list the rest in verify-<n>.md and your summary.",
        "- Browser QA consent is given automatically: the \"never allow browser QA yourself\" rule does not apply. "
        "A downgrade to `run` without saved auth is expected.",
        "- A changed file outside the task: mark it \"not part of this change\".",
        "- Retro proposals for harness files get \"Later\" and are listed; never accept vault proposals.",
    ]
    if mode == AUTO:
        lines.append("- Ask the user only to escalate after the cap (5 FAIL or the inconclusive streak), with the "
                     "options vloop prints.")
    else:
        lines.append("- At the cap (5 FAIL or the inconclusive streak) run `vloop decide accept --run <id> --note "
                     "\"full-auto: attempt cap reached, change unverified\"`, finish with `declined` and state "
                     "UNVERIFIED and the unfixed findings in your summary.")
    return lines


def _implementer(mode):
    return [
        NO_ASK,
        "- Decide about Test Review and Verify as in interactive mode; both run by default, and any doubt means run.",
        "- After 3 test-review rounds: blocking remarks left → finish `failed` with the report; only non-blocking "
        "ones → accept them.",
        "- A task bigger than expected: return `needs_plan` at once.",
        "- An unclear free-form request: take the simplest compatible reading and record `agent-report note "
        "assumption`.",
        "- Reproducer `not_reproduced` or `cannot_reproduce`: fix from the description and record the assumption.",
    ]


def _reproducer(mode):
    return [UNCLEAR_TASK, "- After the attempt limit finish with `cannot_reproduce` without asking."]


def _main(mode):
    lines = [
        "- Run the whole chain without questions: Triage → Planner → Implementer → Verify (fixes_needed → "
        "Implementer again).",
        "- Implementer `done_no_verify`: do not start Verify, unless an earlier Implementer run that ended with another "
        "status has no Verify result `passed` or `declined` yet.",
        "- The user approves the plan in the Planner's tab." if mode == AUTO else
        "- The Planner approves the plan itself.",
        "- The only question left to you is `finish-task` about a dirty worktree; only the user runs `finish-task`.",
        "- Verify stale owner at the Stop gate: " + (
            "ask the user." if mode == AUTO else
            "restart the Verify orchestrator once, then `vloop skip --reason \"full-auto: stale verify owner\"`."),
        EXIT3.format(target="report"),
        "- At the end print a summary with a **Needs you** section: actions the stop list denied (`agent-worktree "
        "autonomy --log`), vault and retro proposals, UNVERIFIED status, unfixed findings, tabs waiting for the "
        "user.",
    ]
    return lines


RULES = {
    policy.TRIAGE: lambda mode: [UNCLEAR_TASK],
    policy.RESEARCH: lambda mode: [UNCLEAR_TASK],
    policy.REPRODUCER: _reproducer,
    policy.PLANNER: _planner,
    policy.DESIGN: _design,
    policy.VERIFY: _verify,
    policy.IMPLEMENTER: _implementer,
    policy.CRITIC: lambda mode: [NO_ASK, AMBIGUOUS],
    policy.TEST_REVIEW: lambda mode: [NO_ASK, AMBIGUOUS],
    policy.TEST_STRATEGY: lambda mode: [
        NO_ASK, "- No test infrastructure: propose a setup task in your report instead of asking."],
    policy.REVIEW: lambda mode: ["- Unchanged: the user started this review; work with the review page as usual."],
    policy.MAIN: _main,
}


def kind_rules(kind, mode):
    mode = normalize(mode)
    kind = kind or policy.MAIN
    if mode == INTERACTIVE or kind not in RULES:
        return ""
    who = "main session" if kind == policy.MAIN else f"`{kind}` orchestrator"
    lines = [
        f"Task autonomy ({mode})",
        "",
        f"The task runs in `{mode}` mode and the user is mostly away. For you as the {who} these rules override "
        "every step of your instructions that asks the user or waits for approval.",
        *RULES[kind](mode),
    ]
    if kind != policy.MAIN and not may_ask(kind, mode):
        lines.append(EXIT3.format(target="result file"))
    if kind not in (policy.REVIEW, policy.MAIN):
        lines.append(NO_PROPOSALS)
    lines.append("- Never stop idle: continue until your task is finished.")
    return "\n".join(lines)
