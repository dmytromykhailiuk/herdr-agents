import itertools
import sys
import unittest
from unittest import mock

from _base import LIB

sys.path.insert(0, str(LIB))

from herdragent import restore  # noqa: E402
from herdragent.hooks import session_start  # noqa: E402

SID = "S"
MAC_PYTHON = "/Library/Frameworks/Python.framework/Versions/3.11/Resources/Python.app/Contents/MacOS/Python"
SUPERVISOR_ARGVS = {
    "mac": [MAC_PYTHON, "/opt/bin/claude-profile", "run", "work", "--", "--resume", SID, "--model", "x"],
    "python3": ["python3", "/opt/bin/claude-profile", "run", "work", "--", "--resume", SID, "--model", "x"],
}
CHILD_ARGVS = {
    "bare": ["claude", "--resume", SID, "--model", "x"],
    "full_path": ["/usr/local/bin/claude", "--resume", SID, "--model", "x"],
}
CHILD_ARGS = ["--resume", SID, "--model", "x"]
SHELL_PID = 100


def proc(pid, argv):
    return {"pid": pid, "name": argv[0].rsplit("/", 1)[-1], "argv": argv, "cmdline": " ".join(argv)}


def info_for(order, sup_argv, child_argv):
    parts = {"shell": proc(SHELL_PID, ["-zsh"]), "supervisor": proc(200, sup_argv), "claude": proc(201, child_argv)}
    return {"shell_pid": SHELL_PID, "foreground_processes": [parts[k] for k in order]}


ORDERS = [
    ("shell", "supervisor", "claude"),
    ("supervisor", "claude"),
    ("claude", "supervisor"),
    ("supervisor", "shell", "claude"),
    ("claude", "shell", "supervisor"),
]


def cases():
    for order, sup, child in itertools.product(ORDERS, SUPERVISOR_ARGVS, CHILD_ARGVS):
        yield order, sup, child


class ArgvFromHerdrTest(unittest.TestCase):
    def test_returns_child_argv(self):
        for order, sup, child in cases():
            with self.subTest(order=order, sup=sup, child=child):
                info = info_for(order, SUPERVISOR_ARGVS[sup], CHILD_ARGVS[child])
                with mock.patch("herdragent.herdr.process_info", return_value=info):
                    self.assertEqual(session_start.argv_from_herdr("w1:p1", 1), CHILD_ARGS)

    def test_supervisor_alone_is_not_claude(self):
        for sup in SUPERVISOR_ARGVS:
            for order in (("supervisor",), ("shell", "supervisor")):
                with self.subTest(sup=sup, order=order):
                    info = info_for(order, SUPERVISOR_ARGVS[sup], CHILD_ARGVS["bare"])
                    with mock.patch("herdragent.herdr.process_info", return_value=info):
                        self.assertIsNone(session_start.argv_from_herdr("w1:p1", 1))

    def test_claude_args_rejects_supervisor_argv(self):
        for sup, argv in SUPERVISOR_ARGVS.items():
            with self.subTest(sup=sup):
                self.assertIsNone(session_start.claude_args(argv))
                self.assertFalse(session_start.is_claude(argv[0]))
                self.assertFalse(restore._is_claude(proc(200, argv)))


class ClassifyTest(unittest.TestCase):
    def classify(self, info, rec_extra=None, pane_extra=None):
        rec = {"session_id": SID, "kind": "session"}
        rec.update(rec_extra or {})
        pane = {"pane_id": "w1:p1"}
        pane.update(pane_extra or {})
        with mock.patch.object(restore, "process_info", return_value=info):
            return restore.classify(rec, pane)[0]

    def test_same_result_with_and_without_supervisor(self):
        for child in CHILD_ARGVS:
            bare = {"shell_pid": SHELL_PID, "foreground_processes": [proc(201, CHILD_ARGVS[child])]}
            for order, sup, c in cases():
                if c != child:
                    continue
                info = info_for(order, SUPERVISOR_ARGVS[sup], CHILD_ARGVS[child])
                for name, rec_extra, pane_extra in (
                        ("native", {}, {}),
                        ("working", {}, {"agent_status": "working"}),
                        ("foreign", {"session_id": "other"}, {}),
                ):
                    with self.subTest(order=order, sup=sup, child=child, case=name):
                        self.assertEqual(self.classify(info, rec_extra, pane_extra),
                                         self.classify(bare, rec_extra, pane_extra))

    def test_expected_states(self):
        info = info_for(("supervisor", "claude"), SUPERVISOR_ARGVS["mac"], CHILD_ARGVS["bare"])
        self.assertEqual(self.classify(info), "native")
        self.assertEqual(self.classify(info, pane_extra={"agent_status": "working"}), "working")
        self.assertEqual(self.classify(info, rec_extra={"session_id": "other"}), "foreign")

    def test_supervisor_only_is_not_claude(self):
        for sup in SUPERVISOR_ARGVS:
            info = info_for(("supervisor",), SUPERVISOR_ARGVS[sup], CHILD_ARGVS["bare"])
            with self.subTest(sup=sup):
                with mock.patch.object(restore, "herdr", return_value=""):
                    self.assertEqual(self.classify(info), "busy")

    def test_supervisor_argv_resume_not_read_as_claude(self):
        info = info_for(("supervisor", "claude"), SUPERVISOR_ARGVS["python3"],
                        ["claude", "--resume", "other", "--model", "x"])
        self.assertEqual(self.classify(info), "foreign")


if __name__ == "__main__":
    unittest.main()
