import os
import sys
import unittest
from unittest import mock

from _base import LIB

sys.path.insert(0, str(LIB))

from herdragent import herdr, restore  # noqa: E402

PROMPTS = (
    "➜  repo git:(main)",
    "➜  repo git:(main) ✗",
    "➜  scratchpad",
    "user@host ~ %",
    "$",
    "❯",
)
NOT_PROMPTS = (
    "Loading…",
    "Would you like to update? [Y/n]",
    "(1/3) installing",
    "",
)


class LooksLikePromptTest(unittest.TestCase):
    def setUp(self):
        herdr._bad_prompt_re.clear()

    def test_prompts(self):
        for line in PROMPTS:
            with self.subTest(line=line):
                self.assertTrue(herdr.looks_like_prompt(line))

    def test_not_prompts(self):
        for line in NOT_PROMPTS:
            with self.subTest(line=line):
                self.assertFalse(herdr.looks_like_prompt(line))

    def test_prompt_endings_exported(self):
        self.assertIn("$", herdr.PROMPT_ENDINGS)

    def test_valid_custom_regex(self):
        with mock.patch.dict(os.environ, {"HERDR_AGENT_PROMPT_RE": r"^ready>> "}):
            self.assertTrue(herdr.looks_like_prompt("ready>> now"))
            self.assertFalse(herdr.looks_like_prompt("something else"))

    def test_invalid_custom_regex_ignored_and_logged_once(self):
        with mock.patch.dict(os.environ, {"HERDR_AGENT_PROMPT_RE": "(unclosed"}), \
                mock.patch.object(herdr, "log") as log:
            self.assertFalse(herdr.looks_like_prompt("Loading…"))
            self.assertFalse(herdr.looks_like_prompt("Loading…"))
            self.assertTrue(herdr.looks_like_prompt("$"))
            self.assertEqual(log.call_count, 1)


class ShellReadyTest(unittest.TestCase):
    def test_wait_shell_ready_robbyrussell(self):
        snap = "x\n➜  repo git:(main) ✗\n"
        with mock.patch.object(herdr, "shell_state", return_value=(True, "➜  repo git:(main) ✗", snap)):
            self.assertTrue(herdr.wait_shell_ready("w1:p1", timeout=5, settle=0.3))

    def test_wait_shell_ready_update_question(self):
        snap = "Would you like to update? [Y/n]"
        with mock.patch.object(herdr, "shell_state", return_value=(True, snap, snap)):
            self.assertFalse(herdr.wait_shell_ready("w1:p1", timeout=1, settle=0.3))


class RestoreClassifyTest(unittest.TestCase):
    def classify(self, last, rec_extra=None):
        info = {"shell_pid": 10, "foreground_processes": [{"pid": 10, "name": "zsh"}]}
        rec = {"session_id": "s1", "marker": None, **(rec_extra or {})}
        with mock.patch.object(restore, "process_info", return_value=info), \
                mock.patch.object(restore, "herdr", return_value=f"old\n{last}\n"):
            return restore.classify(rec, {"pane_id": "w1:p1"})[0]

    def test_robbyrussell_shell(self):
        self.assertEqual(self.classify("➜  repo git:(main) ✗"), "shell")

    def test_robbyrussell_ended(self):
        self.assertEqual(self.classify("➜  repo git:(main)", {"ended_at": 1}), "ended")

    def test_update_question_busy(self):
        self.assertEqual(self.classify("Would you like to update? [Y/n]"), "busy")


if __name__ == "__main__":
    unittest.main()
