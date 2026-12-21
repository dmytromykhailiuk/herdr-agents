import json
import subprocess
import sys
import time
import unittest
from pathlib import Path

from _base import FAKES, LIB
from test_switch_profile import ROOT_SID, SwitchCase

sys.path.insert(0, str(LIB))

from herdragent import results  # noqa: E402
from herdragent.hooks import session_start  # noqa: E402

SHORT_SUBMIT = {"HERDR_AGENT_SUBMIT_DELAYS": "1"}
KNOB_DEFAULTS = {"agent_start_error": None, "agent_start_error_times": 0, "start_blocked": False,
                 "status_after_start": None, "auto_result": True, "lose_prompts": 0}


class SwitchWaitHandoffFlowTest(SwitchCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.reset_knobs)
        self.senv = dict(self.henv, **SHORT_SUBMIT)

    def reset_knobs(self):
        self.fake_set(**KNOB_DEFAULTS)

    def waiter(self, *args, env):
        proc = self.popen_cli("wait", *args, env=env)

        def stop():
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=10)
        self.addCleanup(stop)
        return proc

    def assert_alive(self, proc):
        if proc.poll() is not None:
            out, err = proc.communicate()
            self.fail(f"wait exited {proc.returncode}: {out} {err}")

    def switch_personal(self, *extra):
        return self.run_cli("switch-profile", "--root", ROOT_SID, "--config-dir", str(self.personal),
                            "--target-name", "personal", "--json", *extra, env=self.senv, timeout=90)

    def fake_herdr(self, *args):
        r = subprocess.run([str(FAKES / "herdr"), *args], env=self.henv, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)

    def on_target_env(self, parent):
        env = self.agent_env(parent)
        env["CLAUDE_CONFIG_DIR"] = str(self.personal)
        return env

    def planner_with_child_on_target(self):
        planner = self.spawn("planner", "--kind", "planner")
        self.fake_set(auto_result=False)
        child = self.spawn("explore", "--kind", "readonly", env=self.on_target_env(planner))
        self.fake_set(auto_result=True)
        return planner, child

    def started_waiter(self, aid, env=None, *extra):
        proc = self.waiter(aid, "--json", *extra, env=env or self.henv)
        time.sleep(1.5)
        self.assert_alive(proc)
        return proc

    def agent_prompts(self, text, n_mut):
        return [c for c in self.fake_calls(mutating=True)[n_mut:] if c[:2] == ["agent", "prompt"] and text in c]

    def wait_until(self, check, timeout, what):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(0.1)
        self.fail(f"{what} did not happen in {timeout}s")

    def test_failed_target_and_fallback_make_the_wait_dead_and_keep_the_children(self):
        planner, child = self.planner_with_child_on_target()
        child_tab = self.meta(child)["tab_id"]
        sid = self.meta(planner)["session_id"]
        wait_planner = self.started_waiter(planner)
        self.fake_set(agent_start_error={"code": "boom", "message": "kaput"})

        r = self.switch_personal()

        self.fake_set(agent_start_error=None)
        self.assertEqual(r.returncode, 1, r.stderr)
        doc = r.json()
        self.assertEqual(doc["skipped"], [{"id": child, "reason": "already on the target profile"}])
        self.assertEqual([(e["id"], e.get("dead")) for e in doc["failed"]], [(planner, True)])
        self.assertNotIn(planner, doc["live"])
        self.assertEqual(doc["live"], [child])
        failed = self.meta(planner)["switch_failed"]
        self.assertIn("kaput", failed["error"])

        res = self.communicate(wait_planner, timeout=40)
        self.assertEqual(res.returncode, 5, res.stdout + res.stderr)
        out = res.json()
        self.assertEqual(out["status"], "dead")
        self.assertIn("relaunch on the target profile failed", out["hint"])
        self.assertIn(f"claude --resume {sid}", out["hint"])
        self.assertTrue(self.tab_exists(child_tab))
        self.assertFalse(self.meta(child).get("closed"))
        self.assertNotIn("closed_by", self.meta(child))

        self.spawn("x", "--kind", "planner")
        self.assertTrue(self.tab_exists(child_tab))
        self.assertFalse(self.meta(child).get("closed"))
        self.assertNotIn("closed_by", self.meta(child))
        self.assertNotIn(["tab", "close", child_tab], self.fake_calls(mutating=True))

    def test_fallback_to_the_previous_profile_keeps_the_wait_and_delivers_the_new_result(self):
        planner, child = self.planner_with_child_on_target()
        before_meta, before_rec = self.meta(planner), self.launch_record(planner)
        self.assertEqual(before_rec["env"]["CLAUDE_CONFIG_DIR"], str(self.work))
        wait_planner = self.started_waiter(planner)
        self.fake_set(agent_start_error_times=1)

        r = self.switch_personal()

        self.assertEqual(r.returncode, 1, r.stderr)
        doc = r.json()
        self.assertEqual(doc["switched"], [])
        self.assertEqual([(e["id"], e.get("fallback"), e.get("dead")) for e in doc["failed"]],
                         [(planner, "previous profile", None)])
        self.assertCountEqual(doc["live"], [planner, child])
        meta, rec = self.meta(planner), self.launch_record(planner)
        self.assertEqual(meta["claude_config_dir"], before_meta["claude_config_dir"])
        self.assertEqual(meta["claude_config_dir"], str(self.work))
        self.assertEqual(rec["env"]["CLAUDE_CONFIG_DIR"], str(self.work))
        self.assertEqual(rec["env"], before_rec["env"])
        self.assertEqual(self.env_of(planner)["CLAUDE_CONFIG_DIR"], str(self.work))
        self.assertIsNone(meta["switch_failed"])
        self.assertIsInstance(meta["relaunched_at_ns"], int)

        time.sleep(2.5)
        self.assert_alive(wait_planner)
        again = self.switch_personal("--check")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual([e["id"] for e in again.json()["switched"]], [planner])
        self.assert_alive(wait_planner)

        d = self.done(planner, "rejected", self.write_file("r.md", "new result\n"))
        self.assertEqual(d.returncode, 0, d.stderr)
        res = self.communicate(wait_planner, timeout=40)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(res.json()["status"], "rejected")

    def test_blocked_relaunch_leaves_a_pending_prompt_that_the_wait_sends_once(self):
        planner = self.spawn("planner", "--kind", "planner")
        tabs_before = set(self.fake_tabs())
        waiters = [self.waiter(planner, "--json", env=self.senv) for _ in range(2)]
        time.sleep(1.5)
        for proc in waiters:
            self.assert_alive(proc)
        n_mut = len(self.fake_calls(mutating=True))
        self.fake_set(start_blocked=True)

        r = self.switch_personal()

        self.fake_set(start_blocked=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = r.json()
        self.assertEqual(doc["failed"], [])
        self.assertEqual([(e["id"], e.get("prompt")) for e in doc["switched"]],
                         [(planner, "pending (blocked on a dialog)")])
        self.assertEqual(doc["live"], [planner])
        mutating = self.fake_calls(mutating=True)[n_mut:]
        self.assertEqual([c[2] for c in mutating if c[:2] == ["agent", "start"]], [planner])
        meta = self.meta(planner)
        self.assertTrue(self.tab_exists(meta["tab_id"]))
        self.assertNotIn(meta["tab_id"], tabs_before)
        self.assertEqual(meta["claude_config_dir"], str(self.personal))
        text = results.SWITCH_PROMPTS["idle"].format(target="personal")
        self.assertEqual(meta["pending_switch_prompt"]["text"], text)
        self.assertEqual(self.agent_prompts(text, n_mut), [])

        time.sleep(2.5)
        for proc in waiters:
            self.assert_alive(proc)
        self.assertEqual(self.agent_prompts(text, n_mut), [])
        self.set_pane(planner, agent_status="idle", screen="")
        self.wait_until(lambda: self.meta(planner).get("pending_switch_prompt") is None, 30,
                        "taking the pending prompt")
        time.sleep(3)
        self.assertEqual(len(self.agent_prompts(text, n_mut)), 1)
        self.assertIsNone(self.meta(planner)["pending_switch_prompt"])
        for proc in waiters:
            self.assert_alive(proc)

        d = self.done(planner, "rejected", self.write_file("r.md", "result\n"))
        self.assertEqual(d.returncode, 0, d.stderr)
        for proc in waiters:
            res = self.communicate(proc, timeout=40)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertEqual(res.json()["status"], "rejected")
        self.assertEqual(len(self.agent_prompts(text, n_mut)), 1)

    def switch_blocked(self, aid, state):
        self.fake_set(start_blocked=True)
        r = self.switch_personal()
        self.fake_set(start_blocked=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = r.json()
        self.assertEqual([(e["id"], e["state"], e.get("prompt")) for e in doc["switched"]],
                         [(aid, state, "pending (blocked on a dialog)")])
        text = results.SWITCH_PROMPTS["working"].format(target="personal")
        meta = self.meta(aid)
        self.assertIsNone(meta["relaunch_kept_result_ns"])
        self.assertEqual(meta["pending_switch_prompt"]["text"], text)
        return meta, text

    def append_assistant_text(self, aid, text):
        path = Path(json.loads((self.agent_root / aid / "result.json").read_text(encoding="utf-8"))["transcript_path"])
        now = time.time_ns()
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now // 10**9)) + f".{now // 10**6 % 1000:03d}Z"
        entry = {"type": "assistant", "timestamp": stamp,
                 "message": {"role": "assistant", "model": "fake", "content": [{"type": "text", "text": text}]}}
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        return now

    def test_result_left_by_a_turn_the_relaunch_cut_off_is_not_returned(self):
        aid = self.spawn("worker")
        old = json.loads((self.agent_root / aid / "result.json").read_text(encoding="utf-8"))
        self.assertIn("RESULT: hello", old["message"])
        self.assertGreater(old["written_at_ns"], self.meta(aid)["last_prompt_at_ns"])
        self.set_pane(aid, agent_status="working")
        n_mut = len(self.fake_calls(mutating=True))

        meta, text = self.switch_blocked(aid, "working")

        self.assertGreater(meta["relaunched_at_ns"], old["written_at_ns"])
        self.assertLess(meta["last_prompt_at_ns"], old["written_at_ns"])
        self.set_pane(aid, agent_status="working")
        wait_child = self.started_waiter(aid)
        time.sleep(1.5)
        self.assert_alive(wait_child)
        self.assertEqual(self.agent_prompts(text, n_mut), [])

        self.set_pane(aid, agent_status="idle", screen="")
        res = self.communicate(wait_child, timeout=40)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(res.json()["result"], f"RESULT: {text}")
        self.assertEqual(len(self.agent_prompts(text, n_mut)), 1)

    def test_wait_from_before_the_switch_drops_the_result_the_relaunch_left_behind(self):
        aid = self.spawn("worker")
        path = self.agent_root / aid / "result.json"
        old = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(dict(old, background_tasks=True)), encoding="utf-8")
        wait_child = self.started_waiter(aid)
        n_mut = len(self.fake_calls(mutating=True))

        meta, text = self.switch_blocked(aid, "idle")

        self.assertGreater(meta["relaunched_at_ns"], old["written_at_ns"])
        self.set_pane(aid, agent_status="working")
        time.sleep(2)
        self.assert_alive(wait_child)
        self.assertEqual(self.agent_prompts(text, n_mut), [])

        self.set_pane(aid, agent_status="idle", screen="")
        self.wait_until(lambda: self.meta(aid).get("pending_switch_prompt") is None, 15,
                        "taking the pending prompt")
        res = self.communicate(wait_child, timeout=40)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(res.json()["result"], f"RESULT: {text}")
        self.assertEqual(len(self.agent_prompts(text, n_mut)), 1)

    def test_transcript_text_from_before_the_relaunch_is_not_returned(self):
        aid = self.spawn("worker")
        self.fake_set(auto_result=False)
        s = self.run_cli("send", aid, "--prompt", "second task", env=self.senv)
        self.assertEqual(s.returncode, 0, s.stderr)
        stamp = self.append_assistant_text(aid, "half-done answer to the second task")
        self.assertGreater(stamp, self.meta(aid)["last_prompt_at_ns"])
        env = dict(self.senv, HERDR_AGENT_RESEND_ATTEMPTS="1")
        wait_child = self.started_waiter(aid, env)
        n_mut = len(self.fake_calls(mutating=True))

        meta, text = self.switch_blocked(aid, "working")

        self.assertGreater(meta["relaunched_at_ns"], stamp)
        self.fake_set(lose_prompts=2)
        self.set_pane(aid, agent_status="working")
        time.sleep(2.5)
        self.assert_alive(wait_child)
        self.set_pane(aid, agent_status="done", screen="")
        res = self.communicate(wait_child, timeout=60)
        self.fake_set(lose_prompts=0)
        self.assertNotIn("half-done answer", res.stdout)
        self.assertEqual(res.returncode, 6, res.stdout + res.stderr)
        out = res.json()
        self.assertEqual(out["status"], "no_result")
        self.assertIn("relaunch prompt after the profile switch was not delivered", out["hint"])
        self.assertEqual(len(self.agent_prompts(text, n_mut)), 2)

    def test_result_finished_just_before_the_switch_is_still_delivered(self):
        self.fake_set(auto_result=False)
        aid = self.spawn("worker")
        prompt_ns = self.meta(aid)["last_prompt_at_ns"]
        self.assertFalse((self.agent_root / aid / "result.json").exists())
        self.fake_set(auto_result=True)
        self.fake_herdr("agent", "prompt", aid, "finished before the switch")
        written = json.loads((self.agent_root / aid / "result.json").read_text(encoding="utf-8"))["written_at_ns"]
        self.assertGreater(written, prompt_ns)
        self.assertEqual(self.meta(aid)["last_prompt_at_ns"], prompt_ns)
        self.assertNotEqual(self.meta(aid).get("status"), "done")
        n_mut = len(self.fake_calls(mutating=True))

        r = self.switch_personal()

        self.assertEqual(r.returncode, 0, r.stderr)
        doc = r.json()
        self.assertEqual([(e["id"], e["state"]) for e in doc["switched"]], [(aid, "finished")])
        self.assertEqual([c for c in self.fake_calls(mutating=True)[n_mut:] if c[:2] == ["agent", "prompt"]], [])
        meta = self.meta(aid)
        self.assertGreater(meta["relaunched_at_ns"], written)
        self.assertEqual(meta["last_prompt_at_ns"], prompt_ns)

        res = self.run_cli("wait", aid, "--json", "--timeout", "8", env=self.senv, timeout=60)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(res.json()["result"], "RESULT: finished before the switch")

    def test_every_hint_after_a_relaunch_advises_wait_with_close(self):
        for key, text in results.SWITCH_PROMPTS.items():
            with self.subTest(key):
                self.assertIn("herdr-agent wait <id> --close", text)
                self.assertNotRegex(text, r"wait <id>(?! --close)")
        context = session_start.children_context([{"id": "explore-aaa111"}], "herdr-agent")
        self.assertIn('run "herdr-agent wait <id> --close" in the background', context)
        self.assertNotRegex(context, r"wait <id>(?! --close)")

    def test_wait_with_close_returns_the_new_result_and_closes_the_new_tab(self):
        aid = self.spawn("worker")
        old_tab = self.meta(aid)["tab_id"]
        self.set_status(aid, "working")

        r = self.switch_personal()

        self.assertEqual(r.returncode, 0, r.stderr)
        new_tab = self.meta(aid)["tab_id"]
        self.assertNotEqual(new_tab, old_tab)
        self.assertTrue(self.tab_exists(new_tab))
        res = self.run_cli("wait", aid, "--close", "--json", "--timeout", "30", env=self.senv, timeout=60)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        text = results.SWITCH_PROMPTS["working"].format(target="personal")
        self.assertEqual(res.json()["result"], f"RESULT: {text}")
        self.assertFalse(self.tab_exists(new_tab))
        self.assertFalse((self.agent_root / aid).exists())

    def test_wait_with_close_keeps_the_tab_while_the_agent_is_at_a_dialog(self):
        aid = self.spawn("worker")
        self.set_status(aid, "working")
        meta, _text = self.switch_blocked(aid, "working")

        res = self.run_cli("wait", aid, "--close", "--json", "--timeout", "30", env=self.senv, timeout=60)

        self.assertEqual(res.returncode, 3, res.stdout + res.stderr)
        self.assertEqual(res.json()["status"], "blocked")
        self.assertTrue(self.tab_exists(meta["tab_id"]))
        self.assertFalse(self.meta(aid).get("closed"))


if __name__ == "__main__":
    unittest.main()
