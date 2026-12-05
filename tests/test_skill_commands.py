import re
import sys
import unittest

from _base import CLI, LIB, REPO, IsolatedTestCase

sys.path.insert(0, str(LIB))
from herdragent.hooks import pre_tool  # noqa: E402

FILES = [REPO / "skills" / "orchestrator" / "SKILL.md",
         REPO / "skills" / "herdr-agent" / "SKILL.md",
         *sorted((REPO / "agents").glob("*.md"))]
START = re.compile(r'^(?:"?\$HERDR_AGENT"?|\{\{HERDR_AGENT\}\})\s')
SPAN = re.compile(r"`([^`\n]+)`")


def commands(text):
    found = []
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        candidates = [line.strip()] if fenced else SPAN.findall(line)
        found += [c for c in candidates if START.match(c) and "…" not in c]
    return found


def concretize(command):
    command = command.replace("{{HERDR_AGENT}}", "$HERDR_AGENT")
    command = re.sub(r"\[[^\]]*\]", "", command)
    command = re.sub(r"<([^>]*)>", lambda m: "/abs/" + re.sub(r"\W+", "-", m.group(1)), command)
    command = re.sub(r"(\w)\|\w+", r"\1", command)
    command = command.replace("...", "").replace("--prompt-file /abs/file", "--prompt-file /abs/file.md")
    return command.strip()


class SkillCommandsTest(IsolatedTestCase):
    def allowed(self, command):
        adir = self.root / "repo" / ".agent-session" / "s1" / "task"
        adir.mkdir(parents=True, exist_ok=True)
        env = self.herdr_env(HERDR_AGENT=str(CLI), HERDR_ARTIFACTS_DIR=str(adir))
        command = command.replace("--repo /abs/repo", f"--repo {self.root / 'repo'}")
        payload = {"tool_name": "Bash", "permission_mode": "default", "cwd": str(self.root / "repo"),
                   "tool_input": {"command": command}}
        return pre_tool.bash_allowed(payload, env)

    def test_documented_commands_are_auto_allowed(self):
        checked = 0
        for path in FILES:
            for raw in commands(path.read_text()):
                command = concretize(raw)
                if command.split()[1:2] == ["keys"]:
                    continue
                with self.subTest(file=path.name, command=raw):
                    self.assertTrue(self.allowed(command), command)
                checked += 1
        self.assertGreater(checked, 20)

    def test_orchestrator_skill_states_the_rule(self):
        text = (REPO / "skills" / "orchestrator" / "SKILL.md").read_text()
        self.assertIn("no `VAR=…` lines", " ".join(text.split()))

    def test_variable_assignment_line_is_not_auto_allowed(self):
        command = 'D=/abs/dir\n$HERDR_AGENT run verify --kind verify --prompt-file "$D/x.md"'
        self.assertFalse(self.allowed(command))

    def test_single_line_with_absolute_path_is_auto_allowed(self):
        command = "$HERDR_AGENT run verify --kind verify --prompt-file /abs/dir/x.md"
        self.assertTrue(self.allowed(command))


if __name__ == "__main__":
    unittest.main()
