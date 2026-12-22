import os
import posixpath
import re

from .core import EXIT_USAGE, CliError

TRIAGE, RESEARCH, PLANNER, DESIGN, CRITIC, REPRODUCER, IMPLEMENTER, VERIFY = (
    "triage", "research", "planner", "design", "critic", "reproducer", "implementer", "verify")
TEST_STRATEGY, TEST_REVIEW = "test-strategy", "test-review"
REVIEW = "review"
READONLY, WRITER, WORKER, VAULT, VERIFIER = "readonly", "writer", "worker", "vault", "verifier"
LEGACY = "legacy"
MAIN = "main"

ORCHESTRATOR_KINDS = (TRIAGE, RESEARCH, PLANNER, DESIGN, CRITIC, REPRODUCER, IMPLEMENTER, VERIFY,
                     TEST_STRATEGY, TEST_REVIEW, REVIEW)
LEAF_KINDS = (READONLY, WRITER, WORKER, VAULT, VERIFIER)
ALL_KINDS = ORCHESTRATOR_KINDS + LEAF_KINDS + (LEGACY,)
BASH_GUARDED_KINDS = tuple(k for k in ORCHESTRATOR_KINDS if k not in (VERIFY, REPRODUCER))
IMPLEMENTER_REPORT_RE = re.compile(r"implementation-\d+\.md")

ALLOWED = {
    MAIN: (WORKER, READONLY, VAULT, VERIFIER, TRIAGE, RESEARCH, PLANNER, DESIGN, REPRODUCER, IMPLEMENTER, VERIFY,
           REVIEW, LEGACY),
    PLANNER: (RESEARCH, DESIGN, CRITIC, TEST_STRATEGY, REPRODUCER, VAULT, READONLY),
    TRIAGE: (READONLY, VAULT),
    RESEARCH: (READONLY, VAULT, REPRODUCER),
    DESIGN: (READONLY, VAULT),
    CRITIC: (READONLY, VAULT),
    REPRODUCER: (READONLY, VAULT, VERIFIER),
    IMPLEMENTER: (WRITER, REPRODUCER, TEST_REVIEW),
    TEST_STRATEGY: (READONLY, VAULT),
    TEST_REVIEW: (READONLY, VAULT),
    VERIFY: (VERIFIER, VAULT),
    REVIEW: (READONLY, VAULT),
    LEGACY: (READONLY,),
}

DONE_STATUSES = {
    TRIAGE: ("implement", "plan"),
    RESEARCH: ("done",),
    PLANNER: ("approved", "rejected", "cancelled"),
    DESIGN: ("approved", "cancelled"),
    CRITIC: ("done",),
    REPRODUCER: ("reproduced", "not_reproduced", "cannot_reproduce"),
    IMPLEMENTER: ("done", "done_no_verify", "needs_plan", "failed"),
    VERIFY: ("passed", "fixes_needed", "declined"),
    TEST_STRATEGY: ("proposed", "not_needed"),
    TEST_REVIEW: ("passed", "issues_found"),
    REVIEW: ("approved", "fixes_needed", "needs_plan", "cancelled"),
}
DEFAULT_DONE_STATUSES = ("done",)
FORMAT_CHECKED_STATUSES = ("approved", "fixes_needed")

AGENT_KINDS = {
    "triage-researcher": TRIAGE,
    "research-orchestrator": RESEARCH,
    "planner-orchestrator": PLANNER,
    "design-orchestrator": DESIGN,
    "critic-orchestrator": CRITIC,
    "reproducer-orchestrator": REPRODUCER,
    "implementer-orchestrator": IMPLEMENTER,
    "verify-orchestrator": VERIFY,
    "test-strategy-orchestrator": TEST_STRATEGY,
    "test-review-orchestrator": TEST_REVIEW,
    "review-orchestrator": REVIEW,
}
PLUGIN_PREFIX = "herdr-agents:"
READONLY_ROLES = ("explore", "plan")
VAULT_ROLES = ("vault-keeper", "vault-reviewer")
VERIFIER_ROLES = ("vault-retro",)


def _norm_role(role):
    from .roles import sanitize_role
    return sanitize_role(role) if role else ""


def agent_kind(agent):
    if not agent:
        return None
    name = agent[len(PLUGIN_PREFIX):] if agent.startswith(PLUGIN_PREFIX) else agent
    return AGENT_KINDS.get(name)


def validate_kind(kind):
    if kind not in ALL_KINDS:
        raise CliError(f"unknown --kind {kind!r} (allowed: {', '.join(ALL_KINDS)})", EXIT_USAGE)
    return kind


def infer_kind(role=None, agent=None, read_only=False, explicit_kind=None, delegate=False):
    if explicit_kind:
        return validate_kind(explicit_kind)
    kind = agent_kind(agent)
    if kind:
        return kind
    r = _norm_role(role)
    if r in READONLY_ROLES or read_only:
        return READONLY
    if r in VAULT_ROLES or (agent or "").startswith("agent-vault:"):
        return VAULT
    if r.startswith("verify-") or r in VERIFIER_ROLES or (agent or "").startswith("agent-verify-loop:"):
        return VERIFIER
    if delegate:
        return LEGACY
    return WORKER


def parent_kind(env=None):
    env = os.environ if env is None else env
    delegate = env.get("HERDR_AGENT_MAY_DELEGATE") == "1"
    kind = env.get("HERDR_AGENT_KIND")
    if kind:
        kind = kind if kind in ALL_KINDS else WORKER
        return LEGACY if delegate and kind in LEAF_KINDS else kind
    try:
        depth = int(env.get("HERDR_AGENT_DEPTH") or 0)
    except ValueError:
        depth = 0
    if depth <= 0:
        return MAIN
    return LEGACY if delegate else WORKER


def allowed_children(kind):
    return ALLOWED.get(kind or MAIN, ())


def may_spawn(parent, child):
    return child in allowed_children(parent)


def check_spawn(parent, child):
    parent = parent or MAIN
    if may_spawn(parent, child):
        return
    allowed = allowed_children(parent)
    raise CliError(f"{parent} may not launch {child} (allowed: {', '.join(allowed) if allowed else 'none'})",
                   EXIT_USAGE)


def is_orchestrator(kind):
    return kind in ORCHESTRATOR_KINDS


def guards_bash(kind):
    return kind in BASH_GUARDED_KINDS


def write_scope_allows(kind, rel):
    if kind != IMPLEMENTER:
        return True
    rel = str(rel)
    if rel.startswith("/") or ".." in rel.split("/") or posixpath.normpath(rel) != rel:
        return False
    return rel.startswith("prompts/") or bool(IMPLEMENTER_REPORT_RE.fullmatch(rel))


def default_interactive(kind):
    return is_orchestrator(kind)


def done_statuses(kind):
    return DONE_STATUSES.get(kind, DEFAULT_DONE_STATUSES)


def legacy_policy(env=None):
    env = os.environ if env is None else env
    return env.get("HERDR_AGENTS_POLICY") == "legacy"
