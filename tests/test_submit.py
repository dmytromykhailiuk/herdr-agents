import json
import os
import shutil
import stat
import sys
import time
import unittest
from unittest import mock

from _base import FAKES, LIB, IsolatedTestCase
from _t1base import T1TestCase
from test_cli import CliTestCase

sys.path.insert(0, str(LIB))

from herdragent import spawn  # noqa: E402

RULE = "─" * 60
SESSION_START_RECORDS = [
    {"type": "attachment", "attachment": {"type": "hook_success", "hookEvent": "SessionStart"}},
    {"type": "attachment", "attachment": {"type": "hook_additional_context", "hookEvent": "SessionStart"}},
]


LOSING_HERDR = '''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
if argv[:2] == ["agent", "prompt"]:
    log = os.environ["LOSE_PROMPT_LOG"]
    with open(log, "a", encoding="utf-8") as f:
        f.write(argv[3] + "\\0")
    with open(log, encoding="utf-8") as f:
        n = f.read().count("\\0")
    if n <= int(os.environ.get("LOSE_PROMPTS", "0")):
        print(json.dumps({"id": "lost", "result": {"type": "ok"}}))
        sys.exit(0)
os.execv(sys.executable, [sys.executable, os.environ["FAKE_HERDR_BIN"], *argv])
'''


def enter_calls(calls):
    return [c for c in calls if c[:2] == ["agent", "send-keys"] and "enter" in c]


def prompt_calls(calls):
    return [c for c in calls if c[:2] == ["agent", "prompt"]]


class ScreenParsingTest(unittest.TestCase):
    def test_box_between_two_rules(self):
        snap = f"old\n{RULE}\n❯ hello world\n{RULE}\n  status"
        self.assertEqual(spawn.input_box(snap), "❯ hello world")

    def test_only_bottom_rule_visible(self):
        snap = "tail of a tall prompt\nlast line here\n" + RULE + "\n  status"
        self.assertEqual(spawn.input_box(snap), "tail of a tall prompt\nlast line here")

    def test_no_rule(self):
        self.assertEqual(spawn.input_box("nothing"), "")

    def test_pending_matches_last_line_not_first(self):
        prompt = "first line\n" + "middle\n" * 50 + "the very last line of it\n"
        box = "...\nthe very last line of it"
        self.assertTrue(spawn.prompt_pending(box, prompt))
        self.assertFalse(spawn.prompt_pending("first line", prompt))

    def test_pending_wrapped_and_pasted(self):
        self.assertTrue(spawn.prompt_pending("❯ [Pasted text #1 +40 lines]", "x"))
        self.assertTrue(spawn.prompt_pending("the very last\n line of it", "a\nthe very last line of it"))

    def test_pending_soft_wrapped_mid_word(self):
        prompt = "Please review the change in src/module/file.py and report findings"
        box = "❯ Please review the change in src/module/fi\n  le.py and report findi\n  ngs"
        self.assertTrue(spawn.prompt_pending(box, prompt))
        self.assertFalse(spawn.prompt_pending("❯ something else entirely", prompt))

    def test_empty_box_is_not_pending(self):
        self.assertFalse(spawn.prompt_pending("  ❯ ", "something"))


class TranscriptTest(IsolatedTestCase):
    def write(self, sid, entries):
        d = self.claude_dir / "projects" / "-x"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{sid}.jsonl").write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")

    def meta(self):
        return {"session_id": "sid-1", "claude_config_dir": str(self.claude_dir)}

    def test_user_entry_after_prompt(self):
        since = time.time_ns() - 10**9
        ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        self.write("sid-1", [{"type": "user", "timestamp": ts, "message": {}}])
        self.assertTrue(spawn.transcript_has_user_turn(self.meta(), since - 5 * 10**9))

    def test_older_user_entry_ignored(self):
        self.write("sid-1", [{"type": "user", "timestamp": "2020-01-01T00:00:00.000Z"}])
        self.assertFalse(spawn.transcript_has_user_turn(self.meta(), time.time_ns()))

    def test_meta_and_assistant_entries_ignored(self):
        self.write("sid-1", [{"type": "user", "isMeta": True}, {"type": "assistant"}])
        self.assertFalse(spawn.transcript_has_user_turn(self.meta(), 0))

    def test_missing_transcript(self):
        self.assertFalse(spawn.transcript_has_user_turn(self.meta(), 0))

    def test_queued_prompt_counts_as_a_turn(self):
        ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        for op, expected in (("enqueue", True), ("dequeue", True), ("remove", False)):
            with self.subTest(op=op):
                self.write("sid-1", [{"type": "queue-operation", "operation": op, "timestamp": ts}])
                self.assertEqual(spawn.transcript_has_user_turn(self.meta(), time.time_ns() - 5 * 10**9), expected)

    def test_session_start_records_are_not_a_turn(self):
        ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        self.write("sid-1", [dict(e, timestamp=ts) for e in SESSION_START_RECORDS])
        self.assertFalse(spawn.transcript_has_user_turn(self.meta(), time.time_ns() - 5 * 10**9))


class StuckPromptTest(CliTestCase):
    def setUp(self):
        super().setUp()
        self.henv = self.herdr_env(HERDR_AGENT_SUBMIT_DELAYS="0.6,0.6,0.6")

    def pane(self):
        return next(iter(self.fake_panes().values()))

    def test_short_prompt_gets_one_enter(self):
        self.fake_set(prompt_stuck=1)
        self.spawn(prompt="short prompt")
        self.assertEqual(len(enter_calls(self.fake_calls())), 1)
        self.assertEqual(self.pane()["prompts"], 1)
        self.assertNotIn("pending_prompt", self.pane())

    def test_tall_prompt_beyond_visible_rows_gets_enter(self):
        self.fake_set(prompt_stuck=1, screen_rows=40)
        prompt = "TOP LINE\n" + "\n".join(f"body {i}" for i in range(150)) + "\nBOTTOM LINE"
        self.spawn(prompt=prompt)
        self.assertEqual(len(enter_calls(self.fake_calls())), 1)
        self.assertNotIn("pending_prompt", self.pane())

    def test_second_enter_when_one_is_not_enough(self):
        self.fake_set(prompt_stuck=2)
        self.spawn(prompt="needs two")
        self.assertEqual(len(enter_calls(self.fake_calls())), 2)
        self.assertNotIn("pending_prompt", self.pane())

    def test_submitted_prompt_never_gets_enter(self):
        self.spawn(prompt="fine")
        self.assertEqual(enter_calls(self.fake_calls()), [])

    def losing_env(self, lose, **extra):
        wrapper = self.root / "losing-herdr"
        wrapper.write_text(LOSING_HERDR, encoding="utf-8")
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
        self.lose_log = self.root / "prompts.log"
        return self.herdr_env(HERDR_AGENT_SUBMIT_DELAYS="0.2", HERDR_BIN_PATH=str(wrapper),
                              FAKE_HERDR_BIN=str(FAKES / "herdr"), LOSE_PROMPT_LOG=str(self.lose_log),
                              LOSE_PROMPTS=str(lose), **extra)

    def sent_prompts(self):
        return [p for p in self.lose_log.read_text(encoding="utf-8").split("\0") if p]

    def meta_of(self, aid):
        return json.loads((self.agent_root / aid / "meta.json").read_text(encoding="utf-8"))

    def test_lost_prompt_is_resent_and_the_turn_starts(self):
        r = self.run_cli("spawn", "worker", "--prompt", "lost once", env=self.losing_env(1))
        self.assertEqual(r.returncode, 0, r.stderr)
        aid = r.stdout.strip()
        self.assertEqual(self.sent_prompts(), ["lost once", "lost once"])
        self.assertIn(f"{aid}: prompt was lost, re-sending (1/2)", r.stderr)
        self.assertEqual(self.pane()["prompts"], 1)
        self.assertEqual(enter_calls(self.fake_calls()), [])
        self.assertEqual(self.meta_of(aid)["status"], "working")

    def test_run_exits_with_hint_when_prompt_never_arrives(self):
        r = self.run_cli("run", "worker", "--prompt", "never", "--timeout", "0", env=self.losing_env(99), timeout=60)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(self.sent_prompts(), ["never"] * 3)
        self.assertIn("re-sending (2/2)", r.stderr)
        self.assertIn("prompt was not delivered", r.stderr)
        aid = self.agent_dirs()[0]
        prompt_md = str(self.agent_root / aid / "prompt.md")
        self.assertIn(f"send {aid} --prompt-file {prompt_md}", r.stderr)
        meta = self.meta_of(aid)
        self.assertEqual((meta["status"], meta["error"]), ("error", "prompt was not delivered"))
        self.assertEqual(len(self.fake_tabs()), 1)
        self.assertNotIn(["tab", "close"], [c[:2] for c in self.fake_calls()])
        self.assertEqual(self.pane().get("prompts"), 0)

    def test_send_exits_with_hint_when_prompt_never_arrives(self):
        aid = self.spawn(prompt="first")
        r = self.run_cli("send", aid, "--prompt", "second", env=self.losing_env(99))
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(self.sent_prompts(), ["second"] * 3)
        self.assertIn("prompt was not delivered", r.stderr)
        self.assertIn(f"send {aid} --prompt-file ", r.stderr)
        hint_file = r.stderr.split("--prompt-file ", 1)[1].split("`", 1)[0].strip()
        with open(hint_file, encoding="utf-8") as f:
            self.assertEqual(f.read(), "second")
        self.assertEqual((self.agent_root / aid / "prompt.md").read_text(encoding="utf-8"), "first")
        self.assertEqual(len(self.fake_tabs()), 1)

    def test_resend_disabled_keeps_old_behaviour(self):
        r = self.run_cli("spawn", "worker", "--prompt", "lost", env=self.losing_env(1, HERDR_AGENT_RESEND_ATTEMPTS="0"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.sent_prompts(), ["lost"])
        self.assertNotIn("re-sending", r.stderr)
        self.assertEqual(self.meta_of(r.stdout.strip())["status"], "working")

    def test_follow_up_send_gets_enter(self):
        aid = self.spawn(prompt="first")
        self.fake_set(prompt_stuck=1)
        r = self.run_cli("send", aid, "--prompt", "second", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(enter_calls(self.fake_calls())), 1)
        self.assertEqual(self.pane()["prompts"], 2)


class GuardTest(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, self.herdr_env(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def stuck_pane(self, status):
        self.fake_add_pane(
            pane_id="w1:p9", agent_status=status, agent="claude", agent_name="a-1",
            process_argv=["claude"], pending_prompt="hello there", stuck_left=1,
            agent_session={"agent": "claude", "kind": "id", "source": "x", "value": "sid"},
        )
        self.fake_set(prompt_stuck=1)

    def run_submit(self, attempts=0):
        meta = {"id": "a-1", "pane_id": "w1:p9", "session_id": "sid",
                "last_prompt_at_ns": time.time_ns() - 2 * 10**9, "claude_config_dir": str(self.claude_dir)}
        return spawn.ensure_submitted(meta, "hello there", delays=(0.6, 0.6), attempts=attempts)

    def empty_box_pane(self, status):
        self.fake_add_pane(pane_id="w1:p9", agent_status=status, agent="claude", agent_name="a-1",
                           process_argv=["claude"], screen=f"{RULE}\n❯ \n{RULE}\n",
                           agent_session={"agent": "claude", "kind": "id", "source": "x", "value": "sid"})

    def test_blocked_agent_never_gets_enter(self):
        self.stuck_pane("blocked")
        self.run_submit()
        self.assertEqual(enter_calls(self.fake_calls()), [])

    def test_working_agent_never_gets_enter(self):
        self.stuck_pane("working")
        self.run_submit()
        self.assertEqual(enter_calls(self.fake_calls()), [])

    def test_idle_agent_with_pending_prompt_gets_enter(self):
        self.stuck_pane("idle")
        self.run_submit()
        self.assertEqual(len(enter_calls(self.fake_calls())), 1)

    def test_idle_agent_with_empty_box_gets_no_enter(self):
        self.fake_add_pane(pane_id="w1:p9", agent_status="idle", agent="claude", agent_name="a-1",
                           process_argv=["claude"], screen=f"{RULE}\n❯ \n{RULE}\n")
        self.run_submit()
        self.assertEqual(enter_calls(self.fake_calls()), [])


    def test_idle_empty_box_without_transcript_is_resent(self):
        self.empty_box_pane("idle")
        self.run_submit(attempts=1)
        self.assertGreaterEqual(len(prompt_calls(self.fake_calls())), 1)

    def test_missing_transcript_is_logged_once_per_attempt(self):
        self.empty_box_pane("working")
        with mock.patch.object(spawn, "log") as log:
            self.run_submit()
        lines = [c.args[0] for c in log.call_args_list if "transcript" in c.args[0]]
        self.assertEqual(len(lines), 1)
        self.assertIn("a-1", lines[0])
        self.assertIn(str(self.claude_dir), lines[0])

    def test_existing_transcript_is_not_logged(self):
        self.empty_box_pane("working")
        d = self.claude_dir / "projects" / "-x"
        d.mkdir(parents=True)
        (d / "sid.jsonl").write_text(json.dumps({"type": "assistant"}) + "\n", encoding="utf-8")
        with mock.patch.object(spawn, "log") as log:
            self.run_submit()
        self.assertEqual([c for c in log.call_args_list if "transcript" in c.args[0]], [])

    def test_user_record_in_transcript_prevents_resend(self):
        self.empty_box_pane("idle")
        d = self.claude_dir / "projects" / "-x"
        d.mkdir(parents=True)
        ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        (d / "sid.jsonl").write_text(json.dumps({"type": "user", "timestamp": ts}) + "\n", encoding="utf-8")
        self.assertEqual(self.run_submit(attempts=2), "submitted")
        self.assertEqual(prompt_calls(self.fake_calls()), [])

    def test_done_or_unknown_agent_with_empty_box_is_resent(self):
        for status in ("done", "unknown"):
            with self.subTest(status=status):
                self.fake_write({})
                shutil.rmtree(self.claude_dir / "projects", ignore_errors=True)
                self.empty_box_pane(status)
                self.run_submit(attempts=1)
                self.assertEqual(len(prompt_calls(self.fake_calls())), 1)

    def test_done_agent_with_pending_prompt_gets_enter(self):
        self.stuck_pane("done")
        self.run_submit()
        self.assertEqual(len(enter_calls(self.fake_calls())), 1)

    def test_unknown_agent_gets_enter_only_after_the_delays(self):
        self.stuck_pane("unknown")
        with mock.patch.object(spawn, "log") as log:
            self.run_submit()
        self.assertEqual(len(enter_calls(self.fake_calls())), 1)
        self.assertIn("pressing Enter (2/2)", " ".join(str(c) for c in log.call_args_list))

    def test_fresh_result_md_counts_as_started(self):
        self.empty_box_pane("idle")
        d = self.agent_root / "a-1"
        d.mkdir(parents=True)
        (d / "result.md").write_text("answer", encoding="utf-8")
        self.assertEqual(self.run_submit(attempts=2), "submitted")
        self.assertEqual(prompt_calls(self.fake_calls()), [])

    def test_blocked_or_working_agent_is_never_resent(self):
        for status in ("blocked", "working"):
            with self.subTest(status=status):
                self.fake_write({})
                self.empty_box_pane(status)
                self.assertEqual(self.run_submit(attempts=2), "submitted")
                self.assertEqual(prompt_calls(self.fake_calls()), [])


class DoneAfterStartTest(CliTestCase):
    """The incident: SessionStart hooks leave herdr at `done`, the pasted prompt never reaches Claude."""

    def setUp(self):
        super().setUp()
        self.henv = self.herdr_env(HERDR_AGENT_SUBMIT_DELAYS="0.3,0.3")

    def pane(self):
        return next(iter(self.fake_panes().values()))

    def sent(self):
        return [c[3] for c in prompt_calls(self.fake_calls())]

    def test_a_lost_prompt_with_done_status_is_resent(self):
        self.fake_set(status_after_start=[["done", None]], lose_prompts=1,
                      transcript_on_lost_prompt=SESSION_START_RECORDS)
        r = self.run_cli("spawn", "worker", "--prompt", "incident prompt", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        aid = r.stdout.strip()
        self.assertIn(f"{aid}: prompt was lost, re-sending (1/2)", r.stderr)
        self.assertEqual(self.sent(), ["incident prompt", "incident prompt"])
        self.assertEqual(self.pane()["lost_prompts"], ["incident prompt"])
        self.assertEqual(self.pane()["prompts"], 1)
        meta = json.loads((self.agent_root / aid / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["last_prompt_path"], str(self.agent_root / aid / "last-prompt.md"))
        self.assertEqual((self.agent_root / aid / "last-prompt.md").read_text(encoding="utf-8"), "incident prompt")

    def test_a_lost_prompt_with_unknown_status_is_resent(self):
        self.fake_set(status_after_start=[["unknown", None]], lose_prompts=1)
        r = self.run_cli("spawn", "worker", "--prompt", "p", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("re-sending (1/2)", r.stderr)
        self.assertEqual(self.sent(), ["p", "p"])

    def test_b_normal_start_with_done_status_sends_once(self):
        self.fake_set(status_after_start=[["done", None]])
        r = self.run_cli("spawn", "worker", "--prompt", "fine", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("re-sending", r.stderr)
        self.assertEqual(self.sent(), ["fine"])
        self.assertEqual(enter_calls(self.fake_calls()), [])
        self.assertEqual(self.pane()["prompts"], 1)

    def test_c_queued_prompt_counts_as_delivered(self):
        self.fake_set(status_after_start=[["done", None]], lose_prompts=1,
                      transcript_on_lost_prompt=[{"type": "queue-operation", "operation": "enqueue",
                                                  "content": "queued"}])
        r = self.run_cli("spawn", "worker", "--prompt", "queued", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("re-sending", r.stderr)
        self.assertEqual(self.sent(), ["queued"])

    def test_working_without_a_signal_waits_and_is_not_resent(self):
        self.fake_set(lose_prompts=1, status_after_lost_prompt=[["working", None]])
        started = time.monotonic()
        r = self.run_cli("spawn", "worker", "--prompt", "busy", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertGreaterEqual(time.monotonic() - started, 0.6)
        self.assertNotIn("re-sending", r.stderr)
        self.assertEqual(self.sent(), ["busy"])


class InteractiveWatchdogTest(T1TestCase):
    def test_d_watchdog_resends_the_last_prompt_after_send_then_notifies(self):
        aid = self.spawn("research", "--kind", "research", prompt="first")
        self.fake_set(lose_prompts=2, status_after_lost_prompt=[["working", 1.0], ["done", None]])
        env = dict(self.henv, HERDR_AGENT_SUBMIT_DELAYS="0.3", HERDR_AGENT_PROMPT_WATCHDOG_S="2")
        r = self.run_cli("send", aid, "--prompt", "second", "--wait", "--timeout", "7", env=env)
        self.assertEqual(r.returncode, 4, r.stderr)
        calls = self.fake_calls()
        prompts = [c for c in calls if c[:2] == ["agent", "prompt"]]
        self.assertEqual([c[3] for c in prompts], ["first", "second", "second"])
        self.assertEqual(r.stderr.count(f"{aid}: prompt was lost after start, re-sending"), 1)
        self.assertIn("did not start a turn either", r.stderr)
        resend_at = max(i for i, c in enumerate(calls) if c[:2] == ["agent", "prompt"])
        self.assertTrue(any(c[:2] == ["notification", "show"] for c in calls[resend_at:]), calls[resend_at:])
        self.assertEqual((self.agent_root / aid / "prompt.md").read_text(encoding="utf-8"), "first")
        self.assertEqual((self.agent_root / aid / "last-prompt.md").read_text(encoding="utf-8"), "second")
        self.assertEqual(self.meta(aid)["watchdog_resent_at_ns"], self.meta(aid)["last_prompt_at_ns"])


class FakeIdsTest(CliTestCase):
    def test_new_ids_skip_seeded_panes(self):
        self.fake_add_pane(pane_id="w1:p1", tab_id="w1:t1")
        self.fake_add_pane(pane_id="w1:p2", tab_id="w1:t2")
        self.fake_add_pane(pane_id="w1:p3", tab_id="w1:t3")
        before = set(self.fake_panes())
        r = self.run_cli("spawn", "w", "--prompt", "x", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        after = self.fake_panes()
        self.assertEqual(len(after), len(before) + 1)
        self.assertTrue(before <= set(after))


if __name__ == "__main__":
    unittest.main()
