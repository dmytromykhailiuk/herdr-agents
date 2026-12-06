import os
import re
import shlex
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import LIB, REPO  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent import context, policy  # noqa: E402
from herdragent.hooks import bash_guard  # noqa: E402

AGENTS = REPO / "agents"
CLI = REPO / "skills" / "herdr-agent" / "bin" / "herdr-agent"
SPAN_RE = re.compile(r"`([^`\n]+)`")
COMMAND_PREFIXES = ('"$HERDR_AGENT" ', "$HERDR_AGENT ", "herdr-agent ", "agent-report ", "git ")
CONTEXT_PREFIXES = ("herdr-agent ", "'", "/")
PLACEHOLDER_RE = re.compile(r"<[^<>\n]*>")
OPTIONAL_RE = re.compile(r"\s*\[[^\[\]\n]*\]\.*")
STATUS_ALTERNATIVES_RE = re.compile(r"(--status\s+)([A-Za-z_]+)(?:\|[A-Za-z_]+)+")
FILE_ARG_RE = re.compile(r"--(?:prompt|result)-file\s+\"?\$HERDR_ARTIFACTS_DIR/([^\"\s]+)\"?")
GUARDED = [(name, kind) for name, kind in policy.AGENT_KINDS.items() if policy.guards_bash(kind)]


def normalize(span, agent_report, bare=False):
    text = span.replace("<n>", "1")
    text = PLACEHOLDER_RE.sub("x1", text)
    text = OPTIONAL_RE.sub("", text)
    text = STATUS_ALTERNATIVES_RE.sub(r"\1\2", text)
    if bare:
        return text.strip()
    if text.startswith("herdr-agent "):
        text = '"$HERDR_AGENT" ' + text[len("herdr-agent "):]
    elif text.startswith("agent-report "):
        text = shlex.quote(agent_report) + " " + text[len("agent-report "):]
    return text.strip()


def command_spans(text, prefixes):
    for span in SPAN_RE.findall(text):
        if "…" in span or span.startswith("vault "):
            continue
        if span.startswith(prefixes):
            yield span


class NormalizeTest(unittest.TestCase):
    AR = "/cfg/plugins/cache/agent-report/agent-report/0.0.0/skills/agent-report/bin/agent-report"

    def test_table(self):
        cases = [
            ('"$HERDR_AGENT" done --status <done|needs_plan|failed> --result-file "$HERDR_ARTIFACTS_DIR/implementation-<n>.md"',
             '"$HERDR_AGENT" done --status x1 --result-file "$HERDR_ARTIFACTS_DIR/implementation-1.md"'),
            ('herdr-agent done --status approved|rejected|cancelled',
             '"$HERDR_AGENT" done --status approved'),
            ('"$HERDR_AGENT" done --status approved --result-file "$HERDR_ARTIFACTS_DIR/plan.md" '
             '--path plan="$HERDR_ARTIFACTS_DIR/plan.md" [--path mockups="$HERDR_ARTIFACTS_DIR/mockups"]',
             '"$HERDR_AGENT" done --status approved --result-file "$HERDR_ARTIFACTS_DIR/plan.md" '
             '--path plan="$HERDR_ARTIFACTS_DIR/plan.md"'),
            ('agent-report note decision "<what>" --why "<why>" [--alt "<rejected>"]',
             f'{self.AR} note decision "x1" --why "x1"'),
            ('git rev-parse --show-toplevel', 'git rev-parse --show-toplevel'),
        ]
        for span, expected in cases:
            with self.subTest(span=span):
                self.assertEqual(normalize(span, self.AR), expected)

    def test_bare_keeps_cli_names(self):
        self.assertEqual(normalize('agent-report note decision "<what>" --why "<why>"', self.AR, bare=True),
                         'agent-report note decision "x1" --why "x1"')
        self.assertEqual(normalize("herdr-agent done --status approved|rejected", self.AR, bare=True),
                         "herdr-agent done --status approved")

    def test_extraction_skips_ellipsis_and_vault(self):
        text = '`"$HERDR_AGENT" …` `vault search x` `git status` `echo hi` `agent-report note decision "a" --why "b"`'
        self.assertEqual(list(command_spans(text, COMMAND_PREFIXES)),
                         ["git status", 'agent-report note decision "a" --why "b"'])


class GuardDocContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="herdr-agents-contract-")))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.config = cls.tmp / "claude"
        cls.agent_report = cls.fake(cls.config / "plugins/cache/agent-report/agent-report/0.0.0/skills/agent-report/bin/agent-report")
        cls.vault = cls.fake(cls.config / "plugins/cache/agent-vault/agent-vault/0.0.0/skills/vault/bin/vault")
        cls.artifacts = cls.tmp / ".agent-session" / "s" / "t"
        cls.artifacts.mkdir(parents=True)
        home = cls.tmp / "home"
        home.mkdir()
        cls.bin = cls.tmp / "bin"
        cls.bin.mkdir()
        (cls.bin / "herdr-agent").symlink_to(CLI)
        (cls.bin / "agent-report").symlink_to(cls.agent_report)
        cls.env = {
            "HERDR_AGENT": str(CLI),
            "HERDR_ARTIFACTS_DIR": str(cls.artifacts),
            "CLAUDE_CONFIG_DIR": str(cls.config),
            "HOME": str(home),
        }

    @staticmethod
    def fake(path):
        path.parent.mkdir(parents=True)
        path.write_text("#!/bin/sh\n", encoding="utf-8")
        path.chmod(0o755)
        return str(path)

    def agent_commands(self, name, bare=False):
        text = (AGENTS / f"{name}.md").read_text(encoding="utf-8")
        return [normalize(span, self.agent_report, bare) for span in command_spans(text, COMMAND_PREFIXES)]

    def context_commands(self, kind):
        text = context.kind_context(kind, env=self.env, cli=str(CLI))
        spans = [s for s in command_spans(text, CONTEXT_PREFIXES) if s.startswith(str(CLI))]
        return [normalize(s, self.agent_report) for s in spans]

    def check(self, kind, commands, label, env=None):
        for cmd in commands:
            with self.subTest(agent=label, cmd=cmd):
                self.assertIsNone(bash_guard.check(cmd, env or self.env, kind, cwd=str(REPO)))

    def test_bare_documented_cli_forms_pass_through_path(self):
        env = dict(self.env, PATH=f"{self.bin}:/usr/bin:/bin")
        seen = []
        for name, kind in GUARDED:
            commands = [c for c in self.agent_commands(name, bare=True)
                        if c.startswith(("herdr-agent ", "agent-report "))]
            seen += commands
            self.check(kind, commands, f"bare:{name}", env)
        self.assertTrue(any(c.startswith("agent-report ") for c in seen), seen)

    def test_every_guarded_kind_has_an_agent_file(self):
        self.assertEqual(len(GUARDED), 9)
        for name, _ in GUARDED:
            self.assertTrue((AGENTS / f"{name}.md").is_file(), name)

    def test_context_commands_pass(self):
        for name, kind in GUARDED:
            with self.subTest(agent=name):
                commands = self.context_commands(kind)
                self.assertGreaterEqual(len(commands), 2, commands)
                self.assertTrue(any(" done " in c for c in commands), commands)
                self.check(kind, commands, f"context:{name}")

    def test_vault_cli_forms_pass(self):
        v = shlex.quote(self.vault)
        commands = [f"{v} resolve", f"{v} guardrails --paths a b", f"V={v}; $V resolve", f"{v} status"]
        self.check(policy.IMPLEMENTER, commands, "vault")

    def test_implementer_write_targets_are_in_scope(self):
        commands = self.agent_commands("implementer-orchestrator")
        targets = [m for cmd in commands for m in FILE_ARG_RE.findall(cmd)]
        self.assertGreaterEqual(len(targets), 4, targets)
        self.assertTrue(any(t.startswith("prompts/") for t in targets), targets)
        self.assertTrue(any(t.startswith("implementation-") for t in targets), targets)
        for rel in targets:
            with self.subTest(rel=rel):
                self.assertTrue(policy.write_scope_allows(policy.IMPLEMENTER, rel))

    def test_extraction_is_not_silently_empty(self):
        for name, _ in GUARDED:
            with self.subTest(agent=name):
                commands = self.agent_commands(name)
                self.assertGreaterEqual(len(commands), 5, commands)
                self.assertTrue(any(" done --status " in c for c in commands), commands)
        review = self.agent_commands("review-orchestrator")
        self.assertIn("git rev-parse --show-toplevel", review)
        self.assertTrue(any(' review serve ' in c for c in review), review)


def _agent_test(name, kind):
    def test(self):
        commands = self.agent_commands(name)
        self.assertTrue(commands, name)
        self.check(kind, commands, name)
    test.__name__ = f"test_documented_commands_pass_{name.replace('-', '_')}"
    return test


for _name, _kind in GUARDED:
    _fn = _agent_test(_name, _kind)
    setattr(GuardDocContractTest, _fn.__name__, _fn)


if __name__ == "__main__":
    unittest.main()
