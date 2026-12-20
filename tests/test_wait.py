import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from _base import LIB

sys.path.insert(0, str(LIB))

from herdragent import core, results, waiting  # noqa: E402

SEC = 1_000_000_000
SINCE = 1_800_000_000 * SEC


def iso(ns):
    return dt.datetime.fromtimestamp(ns / SEC, tz=dt.timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z")


class Clock:
    """Virtual time for waiting.time: sleep() advances it and fires the events that came due."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = 0
        self.events = []

    def at(self, t, fn):
        self.events.append((t, fn))
        self.events.sort(key=lambda e: e[0])

    def monotonic(self):
        return self.now

    def time_ns(self):
        return SINCE + int(self.now * SEC)

    def sleep(self, s):
        self.sleeps += 1
        if self.sleeps > 10_000:
            raise AssertionError("do_wait did not return (virtual sleep limit)")
        self.now += s
        while self.events and self.events[0][0] <= self.now:
            self.events.pop(0)[1]()


class WaitTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="herdr-wait-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.transcript = self.dir / "t.jsonl"
        self.transcript.write_text("")
        self.clock = Clock()
        self.result = None
        self.status = "working"
        self.info_calls = 0
        self.last_text = ""
        self.api_error = False
        self.logs = []
        self.meta = {"id": "w1", "pane_id": "p1", "session_id": "s1", "last_prompt_at_ns": SINCE}
        self.last_text_at = 1 << 62
        self.disk = None
        self.moving = False
        self.sent = []
        self.on_send = None

        self.read_calls = 0

        def read_result(_meta):
            self.read_calls += 1
            if self.read_calls > 100_000:
                raise AssertionError("do_wait did not return (read_result busy loop)")
            return dict(self.result) if self.result else None

        def agent_info(_aid):
            self.info_calls += 1
            if self.info_calls > 100_000:
                raise AssertionError("do_wait did not return (busy loop)")
            return None if self.status is None else {"agent_status": self.status, "pane_id": "p1"}

        patches = {
            "time": self.clock,
            "read_result": read_result,
            "agent_info": agent_info,
            "pane_exists": lambda _p: True,
            "update_meta": lambda _id, base=None, **f: dict(base or {}, **f),
            "screen": lambda _m, **_k: "",
            "transcript_last": lambda _m, s: self.transcript_text(s),
            "transcript_fallback": lambda _m, s: self.transcript_text(s)[0],
            "api_error_check": lambda _m, _s, _t: self.api_error,
            "log": self.logs.append,
            "switching": lambda _aid: self.moving,
            "disk_meta": lambda m: m if self.disk is None else dict(self.disk),
            "take_meta_field": self.take_field,
            "send_prompt": self.send_prompt,
        }
        for name, value in patches.items():
            p = mock.patch.object(waiting, name, value)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("HERDR_AGENT_RESULT_SETTLE_S", None)

    def transcript_text(self, since_ns):
        if self.last_text and self.last_text_at > since_ns:
            return self.last_text, False
        return "", None

    def take_field(self, _aid, key):
        value = (self.disk or {}).get(key)
        if self.disk is not None:
            self.disk[key] = None
        return value

    def send_prompt(self, meta, text):
        self.sent.append(text)
        meta["last_prompt_at_ns"] = self.clock.time_ns()
        if self.disk is not None:
            self.disk["last_prompt_at_ns"] = meta["last_prompt_at_ns"]
        self.status = "working"
        if self.on_send:
            self.on_send()
        return meta, "working", {}

    def relaunch_at(self, t, status="idle", **fields):
        def done():
            self.moving = False
            self.status = status
            self.disk = dict(self.meta, relaunched_at_ns=self.clock.time_ns(), **fields)
        self.moving = True
        self.status = None
        self.clock.at(t, done)

    def entry(self, kind, at_ns, **extra):
        e = {"type": kind, "timestamp": iso(at_ns), **extra}
        if kind == "assistant":
            e["message"] = {"role": "assistant", "content": [{"type": "text", "text": "x"}]}
        with open(self.transcript, "a", encoding="utf-8") as f:
            f.write(json.dumps(e) + "\n")

    def set_result(self, message, written_ns, **extra):
        self.result = {"message": message, "written_at_ns": written_ns, "source": "stop-hook",
                       "transcript_path": str(self.transcript), **extra}

    def wait(self, timeout=0):
        return waiting.do_wait(self.meta, timeout)

    def test_a_pending_messages_waits_for_the_next_result(self):
        w1 = SINCE + 10 * SEC
        self.entry("queue-operation", w1 - SEC // 2, operation="enqueue")
        self.entry("assistant", w1 - SEC // 4)
        self.set_result("interim", w1, pending_messages=True)

        def next_turn():
            self.entry("queue-operation", w1 + SEC // 100, operation="dequeue")
            self.entry("user", w1 + SEC // 50)
            self.entry("assistant", w1 + SEC)
            self.set_result("second", w1 + 2 * SEC)

        self.clock.at(10, next_turn)
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "second"))
        self.assertEqual(sum("queued task notifications" in m for m in self.logs), 1)

    def check_settle_rejects(self, kind, **extra):
        w0, w1 = SINCE + 5 * SEC, SINCE + 8 * SEC
        self.set_result("bg running", w0, background_tasks=["b1"])
        self.clock.at(3, lambda: self.set_result("interim", w1))
        self.clock.at(4, lambda: self.entry(kind, w1 + SEC // 100, **extra))
        self.clock.at(10, lambda: self.set_result("second", w1 + 3 * SEC))
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "second"))
        self.assertEqual(sum("new turn started" in m for m in self.logs), 1)

    def test_b_settle_rejects_a_result_when_a_dequeue_follows(self):
        self.check_settle_rejects("queue-operation", operation="dequeue")

    def test_b_settle_rejects_a_result_when_a_user_entry_follows(self):
        self.check_settle_rejects("user")

    def test_c_simple_agent_returns_without_settle(self):
        self.entry("queue-operation", SINCE - SEC, operation="enqueue")
        self.entry("assistant", SINCE + SEC)
        self.set_result("final", SINCE + 2 * SEC)
        started = time.perf_counter()
        status, text, extra = self.wait()
        self.assertLess(time.perf_counter() - started, 0.5)
        self.assertEqual((status, text, extra["source"]), ("done", "final", "stop-hook"))
        self.assertEqual((self.clock.now, self.clock.sleeps, self.info_calls), (0.0, 0, 0))

    def test_d_risky_result_with_a_quiet_transcript_is_done_after_settle(self):
        w1 = SINCE + 5 * SEC
        self.entry("queue-operation", SINCE + SEC, operation="enqueue")
        self.entry("queue-operation", SINCE + 2 * SEC, operation="dequeue")
        self.entry("assistant", SINCE + 4 * SEC)
        self.set_result("final", w1)
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "final"))
        self.assertGreaterEqual(self.clock.now, waiting.RESULT_SETTLE_S)
        self.assertLess(self.clock.now, waiting.RESULT_SETTLE_S + 1)

    def test_e_pending_with_a_quiet_transcript_is_taken_after_the_grace(self):
        w1 = SINCE + 5 * SEC
        self.entry("queue-operation", w1 - SEC, operation="enqueue")
        self.set_result("only", w1, pending_messages=True)
        status, text, extra = self.wait()
        self.assertEqual((status, text, extra["source"]), ("done", "only", "stop-hook"))
        self.assertGreaterEqual(self.clock.now, waiting.PENDING_GRACE_S)
        self.assertLess(self.clock.now, waiting.PENDING_GRACE_S + 2)
        self.assertTrue(any("taking the last result" in m for m in self.logs))

    def test_e_pending_grace_does_not_take_a_result_once_a_new_turn_started(self):
        w1 = SINCE + 5 * SEC
        self.set_result("interim", w1, pending_messages=True)
        self.entry("queue-operation", w1 + SEC // 100, operation="dequeue")
        self.clock.at(60, lambda: self.set_result("second", w1 + 50 * SEC))
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "second"))
        self.assertGreaterEqual(self.clock.now, 60)

    def test_f_background_tasks_then_final_result(self):
        w0, w1 = SINCE + 5 * SEC, SINCE + 20 * SEC
        self.set_result("bg running", w0, background_tasks=["b1"])
        self.clock.at(15, lambda: self.set_result("final", w1))
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "final"))
        self.assertTrue(any("background tasks still running" in m for m in self.logs))

    def test_g_working_status_during_settle_does_not_block(self):
        w0, w1 = SINCE + 5 * SEC, SINCE + 20 * SEC
        self.set_result("bg running", w0, background_tasks=["b1"])
        self.clock.at(3, lambda: self.set_result("final", w1))
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "final"))
        self.assertEqual(self.status, "working")
        self.assertLess(self.clock.now, 3 + waiting.RESULT_SETTLE_S + 2)

    def test_h_rejected_result_then_interrupted_turn_falls_back_to_the_transcript(self):
        w0, w1 = SINCE + 5 * SEC, SINCE + 8 * SEC
        self.set_result("bg running", w0, background_tasks=["b1"])
        self.clock.at(3, lambda: self.set_result("interim", w1))
        self.clock.at(4, lambda: self.entry("queue-operation", w1 + SEC // 100, operation="dequeue"))

        def interrupted():
            self.status = "idle"
            self.last_text = "partial answer"

        self.clock.at(12, interrupted)
        status, text, extra = self.wait()
        self.assertEqual((status, text, extra["source"]), ("done", "partial answer", "transcript-fallback"))
        self.assertLess(self.clock.now, 12 + 10)

    def test_i_api_error_after_a_quiet_settle_is_reported(self):
        w0, w1 = SINCE + 5 * SEC, SINCE + 20 * SEC
        self.set_result("bg running", w0, background_tasks=["b1"])
        self.clock.at(3, lambda: self.set_result("API Error: overloaded", w1))
        self.api_error = True
        status, text, extra = self.wait()
        self.assertEqual(status, "api_error")
        self.assertIsNone(text)
        self.assertEqual(extra["api_error"], "API Error: overloaded")
        self.assertGreaterEqual(self.clock.now, 3 + waiting.RESULT_SETTLE_S)

    def test_rejected_api_error_is_not_reported(self):
        w0, w1 = SINCE + 5 * SEC, SINCE + 20 * SEC
        self.set_result("bg running", w0, background_tasks=["b1"])
        self.clock.at(3, lambda: self.set_result("API Error: overloaded", w1))
        self.clock.at(4, lambda: self.entry("user", w1 + SEC // 100))

        def next_result():
            self.api_error = False
            self.set_result("final", w1 + 5 * SEC)

        self.api_error = True
        self.clock.at(9, next_result)
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "final"))

    def test_pending_result_of_a_gone_agent_is_taken_at_once(self):
        self.set_result("only", SINCE + 5 * SEC, pending_messages=True)
        self.status = None
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "only"))
        self.assertLess(self.clock.now, 2)

    def test_rejected_result_of_a_gone_agent_reports_dead(self):
        w0, w1 = SINCE + 5 * SEC, SINCE + 8 * SEC
        self.set_result("bg running", w0, background_tasks=["b1"])
        self.clock.at(3, lambda: self.set_result("interim", w1))
        self.clock.at(4, lambda: self.entry("assistant", w1 + SEC))

        def gone():
            self.status = None

        self.clock.at(6, gone)
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("dead", None))

    def test_result_written_before_the_relaunch_is_not_done(self):
        self.meta["relaunched_at_ns"] = SINCE + 10 * SEC
        self.set_result("old", SINCE + 5 * SEC)
        self.status = "idle"
        self.clock.at(20, lambda: self.set_result("new", SINCE + 30 * SEC))
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "new"))
        self.assertGreaterEqual(self.clock.now, 20)

    def test_result_kept_by_the_relaunch_is_done(self):
        self.meta.update(relaunched_at_ns=SINCE + 10 * SEC, relaunch_kept_result_ns=SINCE + 5 * SEC)
        self.set_result("kept", SINCE + 5 * SEC)
        self.status = "idle"
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "kept"))
        self.assertEqual(self.sent, [])

    def test_kept_result_without_a_message_takes_the_transcript_of_its_turn(self):
        self.meta.update(relaunched_at_ns=SINCE + 10 * SEC, relaunch_kept_result_ns=SINCE + 5 * SEC)
        self.last_text, self.last_text_at = "kept answer", SINCE + 4 * SEC
        self.set_result("", SINCE + 5 * SEC)
        self.status = "idle"
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "kept answer"))

    def assert_waits_for_the_new_result(self):
        self.status = "idle"
        self.clock.at(20, lambda: self.set_result("new", SINCE + 30 * SEC))
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "new"))
        self.assertGreaterEqual(self.clock.now, 20)

    def test_kept_mark_does_not_return_another_result_from_before_the_relaunch(self):
        self.meta.update(relaunched_at_ns=SINCE + 10 * SEC, relaunch_kept_result_ns=SINCE + 5 * SEC)
        self.set_result("other", SINCE + 6 * SEC)
        self.assert_waits_for_the_new_result()

    def test_kept_result_older_than_a_later_prompt_is_not_done(self):
        self.meta.update(last_prompt_at_ns=SINCE + 12 * SEC, relaunched_at_ns=SINCE + 10 * SEC,
                         relaunch_kept_result_ns=SINCE + 5 * SEC)
        self.set_result("kept", SINCE + 5 * SEC)
        self.assert_waits_for_the_new_result()

    def test_transcript_text_from_before_the_relaunch_is_not_taken(self):
        self.meta["relaunched_at_ns"] = SINCE + 10 * SEC
        self.last_text, self.last_text_at = "old answer", SINCE + 5 * SEC
        self.status = "idle"
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("no_result", None))

    def test_waiter_from_before_the_switch_sends_the_pending_prompt_once(self):
        self.set_result("bg running", SINCE + SEC, background_tasks=["b1"])
        self.relaunch_at(3, pending_switch_prompt={"text": "relaunch prompt", "at_ns": SINCE + 3 * SEC})

        def answer():
            t = self.clock.now + 2
            self.clock.at(t, lambda: self.set_result("new", SINCE + int(t * SEC)))
            self.clock.at(t, lambda: setattr(self, "status", "idle"))
        self.on_send = answer
        status, text, _ = self.wait(timeout=600)
        self.assertEqual((status, text), ("done", "new"))
        self.assertEqual(self.sent, ["relaunch prompt"])
        self.assertIsNone(self.disk["pending_switch_prompt"])

    def test_background_note_does_not_hang_the_wait_after_a_switch(self):
        self.set_result("bg running", SINCE + SEC, background_tasks=["b1"])
        self.relaunch_at(3, last_prompt_at_ns=SINCE + 3 * SEC + 1)
        status, _, _ = self.wait(timeout=600)
        self.assertEqual(status, "no_result")
        self.assertLess(self.clock.now, 100)
        self.assertEqual(self.sent, [])

    def test_pending_prompt_is_not_sent_while_the_agent_works(self):
        self.disk = dict(self.meta, relaunched_at_ns=SINCE, pending_switch_prompt={"text": "p", "at_ns": SINCE})
        self.clock.at(5, lambda: self.set_result("final", SINCE + 6 * SEC))
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "final"))
        self.assertEqual(self.sent, [])

    def test_switch_failed_reports_dead_with_a_hint(self):
        self.status = None
        self.disk = dict(self.meta, switch_failed={"error": "boom", "at_ns": SINCE + SEC, "target_config_dir": ""})
        status, text, extra = self.wait()
        self.assertEqual((status, text), ("dead", None))
        self.assertEqual(extra["hint"], "relaunch on the target profile failed: boom; its sub-agents were left "
                                        "running; resume it by hand with claude --resume s1")

    def test_switch_failed_null_is_a_plain_death(self):
        self.status = None
        self.disk = dict(self.meta, switch_failed=None)
        status, _, extra = self.wait()
        self.assertEqual(status, "dead")
        self.assertEqual(extra["hint"], "agent exited")

    def test_settle_window_comes_from_the_env(self):
        self.entry("queue-operation", SINCE + SEC, operation="enqueue")
        self.set_result("final", SINCE + 5 * SEC)
        os.environ["HERDR_AGENT_RESULT_SETTLE_S"] = "0"
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "final"))
        self.assertEqual(self.clock.now, 0.0)


class PromptWatchdogTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="herdr-watchdog-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        env = mock.patch.dict(os.environ, {"HERDR_AGENT_ROOT": str(self.dir)}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("HERDR_AGENT_PROMPT_WATCHDOG_S", None)
        agent = self.dir / "w1"
        agent.mkdir()
        (agent / "prompt.md").write_text("first prompt", encoding="utf-8")
        (agent / "last-prompt.md").write_text("second prompt", encoding="utf-8")
        self.last_prompt_path = str(agent / "last-prompt.md")
        self.clock = Clock()
        self.logs = []
        self.reset()

        def herdr(*args, **_kw):
            self.events.append(("herdr", list(args), self.clock.now))
            if args[:2] == ("agent", "prompt") and self.start_on_resend:
                self.started = True
            return {}

        patches = {
            "time": self.clock,
            "fresh_done": lambda _m, _s: None,
            "agent_info": lambda _aid: {"agent_status": self.status, "pane_id": "p1"},
            "pane_exists": lambda _p: True,
            "update_meta": lambda _id, base=None, **f: dict(base or {}, **f),
            "turn_api_error": lambda _m: None,
            "turn_started": lambda _m, _since: self.started,
            "input_empty": lambda _m: self.box_empty,
            "herdr": herdr,
            "ensure_submitted": lambda m, text, **kw: self.events.append(("ensure", text, kw)),
            "notify_waiting": lambda _m, key: self.events.append(("notify", key, self.clock.now)),
            "log": self.logs.append,
        }
        for name, value in patches.items():
            p = mock.patch.object(waiting, name, value)
            p.start()
            self.addCleanup(p.stop)

    def reset(self, status="done"):
        self.meta = {"id": "w1", "pane_id": "p1", "session_id": "s1", "interactive": True,
                     "last_prompt_at_ns": SINCE, "last_prompt_path": self.last_prompt_path}
        self.clock.now, self.clock.sleeps, self.clock.events = 0.0, 0, []
        self.status = status
        self.started = False
        self.box_empty = True
        self.start_on_resend = False
        self.events = []
        self.logs.clear()

    def wait(self, timeout=200):
        return waiting.wait_interactive(self.meta, timeout)

    def prompts(self):
        return [e for e in self.events if e[0] == "herdr" and e[1][:2] == ["agent", "prompt"]]

    def resent_logs(self):
        return [m for m in self.logs if "prompt was lost after start, re-sending" in m]

    def test_d_resends_the_last_prompt_once_then_notifies(self):
        for status in ("done", "idle", "unknown"):
            with self.subTest(status=status):
                self.reset(status)
                status_out, _, _ = self.wait()
                self.assertEqual(status_out, "timeout")
                prompts = self.prompts()
                self.assertEqual([e[1] for e in prompts], [["agent", "prompt", "w1", "second prompt"]])
                self.assertGreaterEqual(prompts[0][2], waiting.PROMPT_WATCHDOG_S)
                self.assertEqual(len(self.resent_logs()), 1)
                self.assertIn(("ensure", "second prompt", {"attempts": 0}), self.events)
                after = [e for e in self.events[self.events.index(prompts[0]):] if e[0] == "notify"]
                self.assertEqual([e[1] for e in after][:1], ["idle"])
                self.assertTrue(any("did not start a turn either" in m for m in self.logs))
                self.assertEqual(self.meta["watchdog_resent_at_ns"], self.meta["last_prompt_at_ns"])
                self.assertGreater(self.meta["last_prompt_at_ns"], SINCE)

    def test_resent_prompt_that_starts_a_turn_is_not_notified_again(self):
        self.start_on_resend = True
        self.wait()
        self.assertEqual(len(self.prompts()), 1)
        resend_at = self.prompts()[0][2]
        self.assertEqual([e for e in self.events if e[0] == "notify" and e[2] >= resend_at], [])
        self.assertFalse(any("did not start a turn either" in m for m in self.logs))

    def test_watchdog_delay_comes_from_the_env(self):
        os.environ["HERDR_AGENT_PROMPT_WATCHDOG_S"] = "5"
        self.wait(timeout=30)
        self.assertEqual(len(self.prompts()), 1)
        self.assertGreaterEqual(self.prompts()[0][2], 5)
        self.assertLess(self.prompts()[0][2], 8)

    def test_resend_happens_once_per_prompt_across_waits(self):
        self.wait()
        self.wait()
        self.assertEqual(len(self.prompts()), 1)
        self.assertEqual(len(self.resent_logs()), 1)

    def test_e_blocked_or_working_agent_gets_no_action(self):
        for status in ("blocked", "working"):
            with self.subTest(status=status):
                self.reset(status)
                self.wait()
                self.assertEqual(self.prompts(), [])
                self.assertEqual(self.resent_logs(), [])
                self.assertNotIn("watchdog_resent_at_ns", self.meta)

    def test_no_action_with_a_turn_signal_or_text_in_the_box(self):
        for started, box_empty in ((True, True), (False, False)):
            with self.subTest(started=started, box_empty=box_empty):
                self.reset()
                self.started, self.box_empty = started, box_empty
                self.wait()
                self.assertEqual(self.prompts(), [])
                self.assertEqual(self.resent_logs(), [])


class InteractiveSwitchTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.meta = {"id": "o1", "pane_id": "p1", "session_id": "s1", "interactive": True,
                     "last_prompt_at_ns": SINCE}
        self.disk = dict(self.meta)
        self.status = None
        self.closed = []
        self.sent = []
        self.done = None
        patches = {
            "time": self.clock,
            "fresh_done": lambda _m, since: self.done if self.done and self.done["at_ns"] > since else None,
            "agent_info": lambda _aid: None if self.status is None else {"agent_status": self.status,
                                                                          "pane_id": "p1"},
            "switching": lambda _aid: False,
            "pane_exists": lambda _p: False,
            "update_meta": lambda _id, base=None, **f: dict(base or {}, **f),
            "disk_meta": lambda _m: dict(self.disk),
            "screen": lambda _m, **_k: "",
            "close_tree": lambda aid, force=True, keep_failed=False: self.closed.append(aid) or [],
            "take_meta_field": self.take_field,
            "send_prompt": self.send_prompt,
            "turn_api_error": lambda _m: None,
            "prompt_watchdog": lambda _m, _s: True,
            "notify_waiting": lambda _m, _k: None,
            "log": lambda _m: None,
        }
        for name, value in patches.items():
            p = mock.patch.object(waiting, name, value)
            p.start()
            self.addCleanup(p.stop)

    def take_field(self, _aid, key):
        value, self.disk[key] = self.disk.get(key), None
        return value

    def send_prompt(self, meta, text):
        self.sent.append(text)
        meta["last_prompt_at_ns"] = self.disk["last_prompt_at_ns"] = self.clock.time_ns()
        self.status = "working"
        return meta, "working", {}

    def test_switch_failed_is_dead_without_closing_the_children(self):
        self.disk["switch_failed"] = {"error": "boom", "at_ns": SINCE + SEC, "target_config_dir": ""}
        status, _, extra = waiting.wait_interactive(self.meta, 30)
        self.assertEqual(status, "dead")
        self.assertEqual(self.closed, [])
        self.assertIn("relaunch on the target profile failed: boom", extra["hint"])
        self.assertIn("claude --resume s1", extra["hint"])

    def test_switch_failed_null_or_older_than_the_turn_cascades_as_before(self):
        for failed in (None, {"error": "old", "at_ns": SINCE - SEC, "target_config_dir": ""}):
            with self.subTest(failed=failed):
                self.closed.clear()
                self.disk["switch_failed"] = failed
                status, _, extra = waiting.wait_interactive(dict(self.meta), 30)
                self.assertEqual(status, "dead")
                self.assertEqual(self.closed, ["o1"])
                self.assertEqual(extra["hint"], "tab/pane was closed")

    def test_pending_prompt_is_sent_to_an_idle_agent_and_old_done_is_ignored(self):
        self.status = "idle"
        self.meta["relaunched_at_ns"] = SINCE + 10 * SEC
        self.disk = dict(self.meta, pending_switch_prompt={"text": "relaunch prompt", "at_ns": SINCE + 10 * SEC})
        self.done = {"status": "approved", "at_ns": SINCE + 5 * SEC}

        def finish():
            self.done = {"status": "rejected", "at_ns": self.clock.time_ns()}
        self.clock.at(20, finish)
        status, _, extra = waiting.wait_interactive(self.meta, 60)
        self.assertEqual((status, extra["done"]["status"]), ("done", "rejected"))
        self.assertEqual(self.sent, ["relaunch prompt"])


class SwitchPromptTakeTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="herdr-take-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        env = mock.patch.dict(os.environ, {"HERDR_AGENT_ROOT": str(self.dir)}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        (self.dir / "a1").mkdir()
        self.meta = {"id": "a1", "last_prompt_at_ns": SINCE, "relaunched_at_ns": SINCE,
                     "pending_switch_prompt": {"text": "relaunch prompt", "at_ns": SINCE}}
        (self.dir / "a1" / "meta.json").write_text(json.dumps(self.meta), encoding="utf-8")
        self.sent = []
        self.lock = threading.Lock()
        self.outcome = "working"

        def send(meta, text):
            with self.lock:
                self.sent.append(text)
            return meta, self.outcome, {}
        for name, value in {"send_prompt": send, "log": lambda _m: None}.items():
            p = mock.patch.object(waiting, name, value)
            p.start()
            self.addCleanup(p.stop)

    def disk(self):
        return json.loads((self.dir / "a1" / "meta.json").read_text(encoding="utf-8"))

    def test_concurrent_waiters_send_the_prompt_once(self):
        n = 8
        barrier = threading.Barrier(n)
        out = []

        def waiter():
            meta = dict(self.meta)
            fresh = waiting.disk_meta(meta)
            barrier.wait()
            out.append(waiting.deliver_switch_prompt(meta, fresh))
        threads = [threading.Thread(target=waiter) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(self.sent, ["relaunch prompt"])
        self.assertEqual(sorted(map(repr, out)), sorted([repr(("working", {}))] + [repr(None)] * (n - 1)))
        self.assertIsNone(self.disk()["pending_switch_prompt"])
        self.assertIsNone(results.take_meta_field("a1", "pending_switch_prompt"))

    def test_busy_agent_keeps_the_prompt_for_the_next_try(self):
        self.outcome = "busy"
        self.assertEqual(waiting.deliver_switch_prompt(dict(self.meta), self.disk())[0], "busy")
        self.assertEqual(self.disk()["pending_switch_prompt"]["text"], "relaunch prompt")
        self.outcome = "working"
        self.assertEqual(waiting.deliver_switch_prompt(dict(self.meta), self.disk())[0], "working")
        self.assertIsNone(waiting.deliver_switch_prompt(dict(self.meta), self.disk()))
        self.assertEqual(self.sent, ["relaunch prompt", "relaunch prompt"])

    def test_null_pending_prompt_sends_nothing(self):
        meta = dict(self.meta, pending_switch_prompt=None)
        (self.dir / "a1" / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        self.assertIsNone(waiting.deliver_switch_prompt(meta, self.disk()))
        self.assertEqual(self.sent, [])


class OrphanSwitchFailedTest(unittest.TestCase):
    def setUp(self):
        failed = {"error": "boom", "at_ns": SINCE, "target_config_dir": ""}
        self.metas = {
            "o": {"id": "o"},
            "f": {"id": "f", "parent_agent_id": "o", "switch_failed": failed},
            "g": {"id": "g", "parent_agent_id": "f"},
            "h": {"id": "h", "parent_agent_id": "o"},
        }
        p = mock.patch.object(waiting, "iter_metas", lambda: iter(self.metas.items()))
        p.start()
        self.addCleanup(p.stop)
        for name, value in {"switching": lambda _a: False, "agent_info": lambda _a: None,
                            "pane_exists": lambda _p: False}.items():
            p = mock.patch.object(waiting, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_descendants_keep_the_subtree_of_a_failed_switch(self):
        self.assertEqual([m["id"] for m in waiting.descendants("o")], ["g", "f", "h"])
        self.assertEqual([m["id"] for m in waiting.descendants("o", keep_failed=True)], ["h"])

    def test_parent_with_a_failed_switch_is_not_gone(self):
        self.assertFalse(waiting.parent_gone(self.metas["g"], self.metas))
        self.metas["f"]["closed"] = True
        self.assertFalse(waiting.parent_gone(self.metas["g"], self.metas))
        self.metas["f"]["switch_failed"] = None
        self.assertTrue(waiting.parent_gone(self.metas["g"], self.metas))


class SettledTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="herdr-wait-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.transcript = self.dir / "t.jsonl"
        self.clock = Clock()
        p = mock.patch.object(waiting, "time", self.clock)
        p.start()
        self.addCleanup(p.stop)
        self.current = None
        p = mock.patch.object(waiting, "read_result", lambda _m: self.current)
        p.start()
        self.addCleanup(p.stop)
        self.r = {"written_at_ns": SINCE, "transcript_path": str(self.transcript)}

    def write(self, *entries):
        with open(self.transcript, "a", encoding="utf-8") as f:
            for e in entries:
                f.write((e if isinstance(e, str) else json.dumps(e)) + "\n")

    def test_quiet_transcript_settles_after_the_window(self):
        self.write({"type": "assistant", "timestamp": iso(SINCE - SEC)},
                   {"type": "system", "timestamp": iso(SINCE + SEC)}, "not json", {"type": "user"})
        self.assertTrue(waiting.settled({"id": "x"}, self.r, 5.0, 0.25))
        self.assertGreaterEqual(self.clock.now, 5.0)

    def test_newer_result_rejects(self):
        self.current = {"written_at_ns": SINCE + 1}
        self.assertFalse(waiting.settled({"id": "x"}, self.r, 5.0, 0.25))
        self.assertEqual(self.clock.now, 0.0)

    def test_later_turn_entries_reject(self):
        for e in ({"type": "assistant"}, {"type": "user"}, {"type": "queue-operation", "operation": "dequeue"}):
            with self.subTest(e=e):
                self.transcript.write_text("")
                self.write(dict(e, timestamp=iso(SINCE + SEC // 100)))
                self.assertFalse(waiting.settled({"id": "x"}, self.r, 5.0, 0.25))

    def test_enqueue_and_earlier_entries_do_not_reject(self):
        self.write({"type": "queue-operation", "operation": "enqueue", "timestamp": iso(SINCE + SEC)},
                   {"type": "queue-operation", "operation": "dequeue", "timestamp": iso(SINCE - SEC)},
                   {"type": "user", "timestamp": iso(SINCE - 1)})
        self.assertTrue(waiting.settled({"id": "x"}, self.r, 1.0, 0.25))

    def test_missing_transcript_settles(self):
        self.r["transcript_path"] = str(self.dir / "missing.jsonl")
        self.assertTrue(waiting.settled({"id": "x"}, self.r, 1.0, 0.25))


class EnvFloatTest(unittest.TestCase):
    def test_parses_and_falls_back(self):
        cases = {"2.5": 2.5, "0": 0.0, " 3 ": 3.0, "": 1.5, "abc": 1.5, "nan": 1.5, "inf": 1.5}
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(core.env_float("X", 1.5, {"X": value}), expected)
        self.assertEqual(core.env_float("X", 1.5, {}), 1.5)

    def test_iso_ns_is_utc(self):
        self.assertEqual(waiting.iso_ns("1970-01-01T00:00:01.250Z"), 1_250_000_000)
        self.assertEqual(waiting.iso_ns("1970-01-01T00:00:01.250"), 1_250_000_000)
        self.assertEqual(waiting.iso_ns("1970-01-01T02:00:01.250+02:00"), 1_250_000_000)
        self.assertIsNone(waiting.iso_ns("garbage"))
        self.assertIsNone(waiting.iso_ns(None))


if __name__ == "__main__":
    unittest.main()
