import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from _base import LIB

sys.path.insert(0, str(LIB))

from herdragent import core, waiting  # noqa: E402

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
            "save_meta": lambda _m: None,
            "screen": lambda _m: "",
            "transcript_last": lambda _m, _s: (self.last_text, False if self.last_text else None),
            "transcript_fallback": lambda _m, _s: self.last_text,
            "api_error_check": lambda _m, _s, _t: self.api_error,
            "log": self.logs.append,
        }
        for name, value in patches.items():
            p = mock.patch.object(waiting, name, value)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("HERDR_AGENT_RESULT_SETTLE_S", None)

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

    def test_settle_window_comes_from_the_env(self):
        self.entry("queue-operation", SINCE + SEC, operation="enqueue")
        self.set_result("final", SINCE + 5 * SEC)
        os.environ["HERDR_AGENT_RESULT_SETTLE_S"] = "0"
        status, text, _ = self.wait()
        self.assertEqual((status, text), ("done", "final"))
        self.assertEqual(self.clock.now, 0.0)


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
