import datetime as dt
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from _base import LIB
from _t1base import T1TestCase

sys.path.insert(0, str(LIB))

from herdragent import results, spawn, switch, trust, waiting  # noqa: E402

ROOT_SID = "sess-root"
FAST = {"HERDR_AGENT_SWITCH_WORKING_S": "1", "HERDR_AGENT_SWITCH_BLOCKED_S": "1",
        "HERDR_AGENT_SWITCH_TERM_S": "1", "HERDR_AGENT_SWITCH_READY_S": "5", "HERDR_AGENT_SWITCH_POLL_S": "0.1"}
PREFIX = "The session was relaunched on another Claude profile (personal)."

FAKE_CLAUDE = textwrap.dedent("""\
    import signal, sys, time
    out, delay, ignore = sys.argv[1], float(sys.argv[2]), int(sys.argv[3])
    hit = sys.argv[4] if len(sys.argv) > 4 else ""
    seen = 0
    def on_term(*_):
        global seen
        seen += 1
        if hit:
            open(hit, "w").close()
        if seen > ignore:
            time.sleep(delay)
            with open(out, "w") as f:
                f.write(repr(time.time()))
            sys.exit(0)
    signal.signal(signal.SIGTERM, on_term)
    while True:
        time.sleep(0.05)
""")


def iso_ago(seconds):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=seconds)).isoformat(timespec="seconds")


class SwitchCase(T1TestCase):
    def setUp(self):
        super().setUp()
        self.work = self.root / "work"
        self.personal = self.root / "personal"
        for d in (self.work, self.personal):
            d.mkdir()
        self.henv = self.herdr_env(CLAUDE_CODE_SESSION_ID=ROOT_SID, CLAUDE_CONFIG_DIR=str(self.work), **FAST)
        self.trust(self.home / ".claude.json", self.root)
        self.trust(self.personal / ".claude.json", self.root)

    def trust(self, config, *paths, value=True):
        data = {}
        if config.exists():
            data = json.loads(config.read_text(encoding="utf-8"))
        for p in paths:
            data.setdefault("projects", {})[str(p)] = {"hasTrustDialogAccepted": value}
        config.write_text(json.dumps(data), encoding="utf-8")

    def switch(self, config_dir="", *extra, env=None, timeout=120):
        args = ["switch-profile", "--root", ROOT_SID, "--config-dir", config_dir, "--target-name", "personal",
                "--json", *extra]
        return self.run_cli(*args, env=env or self.henv, timeout=timeout)

    def launch_record(self, aid):
        return json.loads((self.state_dir / "launches" / f"{self.meta(aid)['session_id']}.json")
                          .read_text(encoding="utf-8"))

    def tree_marker(self):
        return self.state_dir / "switching" / f"{ROOT_SID}.json"

    def agent_marker(self, aid):
        return self.agent_root / aid / "switching.json"

    def wait_for_path(self, path, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if path.exists():
                return
            time.sleep(0.05)
        self.fail(f"{path} did not appear in {timeout}s")

    def sleeper(self):
        proc = subprocess.Popen(["sleep", "600"])
        self.addCleanup(lambda: (proc.kill(), proc.wait()))
        return proc

    def marker(self, aid, started_at=None, pid=None):
        (self.agent_root / aid / "switching.json").write_text(json.dumps({
            "target_config_dir": "", "started_at": started_at or iso_ago(0), "by_pid": pid or os.getpid()}))

    def calls(self):
        return self.fake_read().get("calls", [])

    def prompts_since(self, n, aid):
        return [c["argv"][3] for c in self.calls()[n:] if c["argv"][:3] == ["agent", "prompt", aid]]

    def starts_since(self, n):
        return [c["argv"][2] for c in self.calls()[n:] if c["argv"][:2] == ["agent", "start"]]

    def set_pane(self, aid, **fields):
        pane_id = self.meta(aid)["pane_id"]
        with self.fake_locked() as state:
            state["panes"][pane_id].update(fields)

    def fakes_herdr(self):
        return Path(__file__).resolve().parent / "fakes" / "herdr"

    def fake_claude(self, delay=0.0, ignore=0, hit=None):
        bindir = self.root / "bin"
        bindir.mkdir(exist_ok=True)
        script = bindir / "claude"
        script.write_text(FAKE_CLAUDE, encoding="utf-8")
        out = self.root / f"exited-{time.monotonic_ns()}"
        proc = subprocess.Popen([sys.executable, str(script), str(out), str(delay), str(ignore),
                                 *([str(hit)] if hit else [])])
        threading.Thread(target=proc.wait, daemon=True).start()

        def stop():
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
        self.addCleanup(stop)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            ps = subprocess.run(["ps", "-o", "command=", "-p", str(proc.pid)], capture_output=True, text=True)
            if "claude" in ps.stdout:
                break
            time.sleep(0.05)
        return proc, out


class SwitchProfileTest(SwitchCase):
    def test_no_agents_exits_zero_with_all_keys(self):
        r = self.switch()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.json(), {"switched": [], "skipped": [], "failed": [], "untrusted": [], "live": []})
        self.assertFalse(self.tree_marker().exists())

    def test_deepest_first_and_default_profile_env(self):
        orch = self.spawn("planner", "--kind", "planner")
        child = self.spawn("explore", "--kind", "readonly", env=self.agent_env(orch))
        old_panes = {a: self.meta(a)["pane_id"] for a in (orch, child)}
        n = len(self.calls())
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = r.json()
        self.assertEqual([e["id"] for e in doc["switched"]], [child, orch])
        self.assertEqual(self.starts_since(n), [child, orch])
        self.assertEqual(doc["failed"], [])
        for aid in (orch, child):
            meta, rec = self.meta(aid), self.launch_record(aid)
            self.assertNotEqual(meta["pane_id"], old_panes[aid])
            self.assertEqual(meta["claude_config_dir"], "")
            self.assertEqual(rec["claude_config_dir"], "")
            self.assertNotIn("CLAUDE_CONFIG_DIR", rec["env"])
            self.assertEqual(rec["env"]["CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG"], "1")
            pane_env = self.fake_panes()[meta["pane_id"]]["env"]
            self.assertNotIn("CLAUDE_CONFIG_DIR", pane_env)
            self.assertNotIn(old_panes[aid], self.fake_panes())
            self.assertFalse((self.agent_root / aid / "switching.json").exists())
            starts = [c for c in self.calls()[n:] if c["argv"][:3] == ["agent", "start", aid]]
            self.assertIn("--resume", starts[0]["argv"])
            self.assertIn(meta["session_id"], starts[0]["argv"])

    def test_named_profile_env(self):
        aid = self.spawn("worker")
        r = self.switch(str(self.personal))
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = self.launch_record(aid)
        self.assertEqual(rec["env"]["CLAUDE_CONFIG_DIR"], str(self.personal))
        self.assertEqual(rec["claude_config_dir"], str(self.personal))
        self.assertEqual(self.meta(aid)["claude_config_dir"], str(self.personal))
        self.assertEqual(self.fake_panes()[self.meta(aid)["pane_id"]]["env"]["CLAUDE_CONFIG_DIR"], str(self.personal))

    def test_agent_already_on_target_is_skipped(self):
        aid = self.spawn("worker", env=self.herdr_env(CLAUDE_CODE_SESSION_ID=ROOT_SID,
                                                     CLAUDE_CONFIG_DIR=str(self.personal), **FAST))
        r = self.switch(str(self.personal))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.json()["skipped"], [{"id": aid, "reason": "already on the target profile"}])

    def test_interactive_orchestrator_with_fresh_result_and_live_child_is_relaunched(self):
        orch = self.spawn("planner", "--kind", "planner")
        child = self.spawn("explore", "--kind", "readonly", env=self.agent_env(orch))
        self.assertTrue((self.agent_root / orch / "result.json").exists())
        n = len(self.calls())
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        states = {e["id"]: e["state"] for e in r.json()["switched"]}
        self.assertEqual(states[orch], "idle")
        self.assertEqual(self.prompts_since(n, orch), [results.SWITCH_PROMPTS["idle"].format(target="personal")])
        self.assertEqual(states[child], "finished")
        self.assertEqual(self.prompts_since(n, child), [])

    def test_prompt_variant_follows_state_for_interactive_agents(self):
        working, blocked, idle = (self.spawn(r, "--interactive") for r in ("working", "blocked", "idle"))
        self.set_status(working, "working")
        self.set_status(blocked, "blocked")
        n = len(self.calls())
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        states = {e["id"]: e["state"] for e in r.json()["switched"]}
        self.assertEqual(states, {working: "working", blocked: "blocked", idle: "idle"})
        for aid, key in ((working, "working"), (blocked, "blocked"), (idle, "idle")):
            sent = self.prompts_since(n, aid)
            self.assertEqual(sent, [results.SWITCH_PROMPTS[key].format(target="personal")])
            self.assertTrue(sent[0].startswith(PREFIX))
        self.assertIn("run herdr-agent wait <id> --close again in the background", results.SWITCH_PROMPTS["blocked"])

    def test_non_interactive_agent_that_is_not_finished_always_gets_working_prompt(self):
        working, blocked, idle, done = (self.spawn(r) for r in ("working", "blocked", "idle", "done"))
        self.set_status(working, "working")
        self.set_status(blocked, "blocked")
        (self.agent_root / idle / "result.json").unlink()
        n = len(self.calls())
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        states = {e["id"]: e["state"] for e in r.json()["switched"]}
        self.assertEqual(states, {working: "working", blocked: "blocked", idle: "idle", done: "finished"})
        for aid in (working, blocked, idle):
            self.assertEqual(self.prompts_since(n, aid), [results.SWITCH_PROMPTS["working"].format(target="personal")])
        self.assertEqual(self.prompts_since(n, done), [])

    def edit_result(self, aid, **fields):
        path = self.agent_root / aid / "result.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(dict(doc, **fields)), encoding="utf-8")
        return doc

    def test_lost_background_work_gets_working_prompt(self):
        for flag in ("background_tasks", "pending_messages"):
            with self.subTest(flag=flag):
                aid = self.spawn(f"worker-{flag}")
                self.edit_result(aid, **{flag: True})
                n = len(self.calls())
                r = self.switch("")
                self.assertEqual(r.returncode, 0, r.stderr)
                entry = [e for e in r.json()["switched"] if e["id"] == aid][0]
                self.assertEqual(entry["state"], "idle")
                self.assertEqual(self.prompts_since(n, aid),
                                 [results.SWITCH_PROMPTS["working"].format(target="personal")])

    def test_stale_background_result_gets_working_prompt(self):
        aid = self.spawn("worker")
        doc = self.edit_result(aid, background_tasks=True)
        meta = self.meta(aid)
        meta["last_prompt_at_ns"] = doc["written_at_ns"] + 1
        (self.agent_root / aid / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        n = len(self.calls())
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.json()["switched"][0]["state"], "idle")
        self.assertEqual(self.prompts_since(n, aid), [results.SWITCH_PROMPTS["working"].format(target="personal")])

    def append_transcript_entry(self, aid, api_error=False, entry_type="assistant", tool_only=False,
                                timestamp="2099-01-01T00:00:00.000Z"):
        meta = self.meta(aid)
        path = results.transcript_path_for(meta["session_id"], meta.get("claude_config_dir"))
        content = [{"type": "text", "text": "API Error: 529 overloaded" if api_error else "RESULT: ok"}]
        if tool_only:
            content = [{"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "true"}}]
        entry = {"type": entry_type, "timestamp": timestamp, "message": {"role": entry_type, "content": content}}
        if entry_type == "assistant":
            entry["message"]["model"] = "<synthetic>" if api_error else "fake"
        if api_error:
            entry["isApiErrorMessage"] = True
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def test_idle_agent_that_ended_on_api_error_gets_working_prompt(self):
        aid = self.spawn("worker")
        (self.agent_root / aid / "result.json").unlink()
        self.append_transcript_entry(aid, api_error=True)
        n = len(self.calls())
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.json()["switched"][0]["state"], "idle")
        self.assertEqual(self.prompts_since(n, aid), [results.SWITCH_PROMPTS["working"].format(target="personal")])

    def assert_idle_orchestrator_prompt(self, key, *entries):
        aid = self.spawn("planner", "--interactive")
        for fields in entries:
            self.append_transcript_entry(aid, **fields)
        n = len(self.calls())
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([(e["id"], e["state"]) for e in r.json()["switched"]], [(aid, "idle")])
        self.assertEqual(self.prompts_since(n, aid), [results.SWITCH_PROMPTS[key].format(target="personal")])

    def test_interactive_agent_that_ended_on_api_error_is_told_to_continue(self):
        self.assert_idle_orchestrator_prompt("api_error", {"api_error": True})
        text = results.SWITCH_PROMPTS["api_error"].format(target="personal")
        self.assertTrue(text.startswith(PREFIX))
        self.assertIn("continue it from where you stopped", text)
        self.assertIn("ask the question again and wait for the answer", text)
        self.assertNotIn("Do not continue", text)

    def test_interactive_agent_with_a_normal_last_answer_gets_idle_prompt(self):
        self.assert_idle_orchestrator_prompt("idle", {"api_error": True}, {})

    def test_api_error_followed_only_by_a_user_entry_is_continued(self):
        self.assert_idle_orchestrator_prompt("api_error", {"api_error": True}, {"entry_type": "user"})

    def test_api_error_followed_by_a_tool_only_entry_gets_idle_prompt(self):
        self.assert_idle_orchestrator_prompt("idle", {"api_error": True}, {"tool_only": True})

    def test_api_error_older_than_the_last_prompt_gets_idle_prompt(self):
        self.assert_idle_orchestrator_prompt("idle", {"api_error": True, "timestamp": "2020-01-01T00:00:00.000Z"})

    def test_interactive_agent_with_fresh_done_and_api_error_gets_no_prompt(self):
        aid = self.spawn("planner", "--interactive")
        r = self.done(aid, "done", self.write_file("report.md"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.append_transcript_entry(aid, api_error=True)
        n = len(self.calls())
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.json()["skipped"], [{"id": aid, "reason": "finished"}])
        self.assertEqual(self.prompts_since(n, aid), [])

    def test_non_interactive_idle_agent_without_result_gets_working_prompt(self):
        aid = self.spawn("worker")
        (self.agent_root / aid / "result.json").unlink()
        self.append_transcript_entry(aid, api_error=False)
        n = len(self.calls())
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.json()["switched"][0]["state"], "idle")
        self.assertEqual(r.json()["switched"][0]["prompt"], "sent")
        self.assertEqual(self.prompts_since(n, aid), [results.SWITCH_PROMPTS["working"].format(target="personal")])

    def test_finished_agent_with_api_error_in_transcript_gets_no_prompt(self):
        aid = self.spawn("worker")
        self.append_transcript_entry(aid, api_error=True)
        n = len(self.calls())
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.json()["switched"][0]["state"], "finished")
        self.assertEqual(self.prompts_since(n, aid), [])

    def test_plain_finished_agent_gets_no_working_prompt(self):
        aid = self.spawn("worker")
        n = len(self.calls())
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.json()["switched"][0]["state"], "finished")
        self.assertEqual(self.prompts_since(n, aid), [])

    def test_relaunch_keeps_only_a_result_that_answers_the_current_prompt(self):
        finished = self.spawn("finished")
        written = self.edit_result(finished)["written_at_ns"]
        background = self.spawn("background")
        self.edit_result(background, background_tasks=True)
        stale = self.spawn("stale")
        meta = self.meta(stale)
        meta["last_prompt_at_ns"] = self.edit_result(stale)["written_at_ns"] + 1
        (self.agent_root / stale / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        unfinished = self.spawn("unfinished")
        (self.agent_root / unfinished / "result.json").unlink()
        meta = self.meta(unfinished)
        meta["relaunch_kept_result_ns"] = 1
        (self.agent_root / unfinished / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        states = {e["id"]: e["state"] for e in r.json()["switched"]}
        self.assertEqual(states, {finished: "finished", background: "idle", stale: "idle", unfinished: "idle"})
        kept = self.meta(finished)
        self.assertEqual(kept["relaunch_kept_result_ns"], written)
        self.assertGreater(kept["relaunched_at_ns"], written)
        self.assertLess(kept["last_prompt_at_ns"], written)
        for aid in (background, stale, unfinished):
            self.assertIsNone(self.meta(aid)["relaunch_kept_result_ns"], aid)
            self.assertIsInstance(self.meta(aid)["relaunched_at_ns"], int)

    def test_process_info_error_fails_without_relaunch(self):
        aid = self.spawn("worker")
        tab = self.meta(aid)["tab_id"]
        before = self.launch_record(aid)
        wrapper = self.root / "herdr-process-info-fails"
        wrapper.write_text(textwrap.dedent(f"""\
            #!/bin/sh
            if [ "$1" = pane ] && [ "$2" = process-info ]; then
              echo '{{"error": {{"code": "server_error", "message": "boom"}}}}' >&2
              exit 1
            fi
            exec {sys.executable} {self.fakes_herdr()} "$@"
            """), encoding="utf-8")
        wrapper.chmod(0o755)
        n = len(self.calls())
        r = self.switch("", env=dict(self.henv, HERDR_BIN_PATH=str(wrapper)))
        self.assertEqual(r.returncode, 1, r.stderr)
        doc = r.json()
        self.assertEqual([e["id"] for e in doc["failed"]], [aid])
        self.assertIn("process-info", doc["failed"][0]["error"])
        self.assertEqual(doc["switched"], [])
        self.assertEqual(self.starts_since(n), [])
        self.assertEqual(self.prompts_since(n, aid), [])
        self.assertTrue(self.tab_exists(tab))
        self.assertEqual(self.launch_record(aid)["env"], before["env"])

    def test_start_waits_for_old_process_exit(self):
        aid = self.spawn("worker")
        proc, out = self.fake_claude(delay=1.5)
        self.set_pane(aid, claude_pid=proc.pid)
        n = len(self.calls())
        r = self.switch("", env=dict(self.henv, HERDR_AGENT_SWITCH_TERM_S="10"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(out.exists(), "the fake claude never got SIGTERM")
        exited = float(out.read_text())
        start = [c for c in self.calls()[n:] if c["argv"][:3] == ["agent", "start", aid]]
        self.assertEqual(len(start), 1)
        self.assertGreater(start[0]["ts"], exited)

    def test_second_sigterm(self):
        aid = self.spawn("worker")
        proc, out = self.fake_claude(ignore=1)
        self.set_pane(aid, claude_pid=proc.pid)
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(out.exists())
        self.assertEqual([e["id"] for e in r.json()["switched"]], [aid])

    def test_process_that_survives_is_failed_and_not_killed(self):
        aid = self.spawn("worker")
        before = self.launch_record(aid)
        proc, _out = self.fake_claude(ignore=99)
        self.set_pane(aid, claude_pid=proc.pid)
        n = len(self.calls())
        r = self.switch("")
        self.assertEqual(r.returncode, 1, r.stderr)
        doc = r.json()
        self.assertEqual([e["id"] for e in doc["failed"]], [aid])
        self.assertIsNone(proc.poll())
        self.assertEqual(self.starts_since(n), [])
        self.assertEqual(self.launch_record(aid)["env"], before["env"])
        self.assertFalse((self.agent_root / aid / "switching.json").exists())

    def test_non_claude_pid_is_not_signalled(self):
        aid = self.spawn("worker")
        sleeper = subprocess.Popen(["sleep", "30"])
        self.addCleanup(lambda: (sleeper.kill(), sleeper.wait()))
        self.set_pane(aid, claude_pid=sleeper.pid)
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNone(sleeper.poll())

    def test_check_untrusted_refuses_without_changes(self):
        aid = self.spawn("worker")
        (self.home / ".claude.json").write_text(json.dumps({"projects": {}}), encoding="utf-8")
        before_meta, before_rec = self.meta(aid), self.launch_record(aid)
        n_mut = len(self.fake_calls(mutating=True))
        holder = self.sleeper()
        for extra in (("--check",), (), ("--hold-pid", str(holder.pid))):
            with self.subTest(extra=extra):
                r = self.switch("", *extra)
                self.assertEqual(r.returncode, 8, r.stderr)
                doc = r.json()
                self.assertEqual(doc["untrusted"], [str(self.root)])
                self.assertEqual(doc["switched"], [])
                for key in ("skipped", "failed"):
                    self.assertIn(key, doc)
                self.assertFalse(self.tree_marker().exists())
        self.assertEqual(len(self.fake_calls(mutating=True)), n_mut)
        self.assertEqual(self.meta(aid), before_meta)
        self.assertEqual(self.launch_record(aid), before_rec)
        self.assertFalse((self.agent_root / aid / "switching.json").exists())
        self.assertFalse(self.tree_marker().exists())

    def test_check_lists_without_changes(self):
        aid = self.spawn("worker")
        before = self.meta(aid)
        n_mut = len(self.fake_calls(mutating=True))
        r = self.switch("", "--check")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.json()["switched"], [{"id": aid, "session_id": before["session_id"]}])
        self.assertEqual(r.json()["live"], [aid])
        self.assertEqual(len(self.fake_calls(mutating=True)), n_mut)
        self.assertEqual(self.meta(aid), before)
        self.assertFalse(self.tree_marker().exists())

    def test_lock_held_refuses(self):
        self.spawn("worker")
        path = self.state_dir / "restore.lock"
        holder = self.sleeper()
        for extra in ((), ("--hold-pid", str(holder.pid))):
            with self.subTest(extra=extra):
                with open(path, "w") as f:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    n_mut = len(self.fake_calls(mutating=True))
                    r = self.switch("", *extra)
                self.assertEqual(r.returncode, 8, r.stderr)
                self.assertIn("error", r.json())
                self.assertEqual(r.json()["live"], [])
                self.assertEqual(len(self.fake_calls(mutating=True)), n_mut)
                self.assertFalse(self.tree_marker().exists())

    def test_usage(self):
        r = self.run_cli("switch-profile", "--root", ROOT_SID, env=self.henv)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--config-dir", r.stderr)
        r = self.run_cli("switch-profile", "--root", ROOT_SID, "--config-dir", "", "--hold-pid", "0", env=self.henv)
        self.assertEqual(r.returncode, 2)


class TreeMarkerTest(SwitchCase):
    def agent_dirs(self):
        return sorted(p.name for p in self.agent_root.iterdir()) if self.agent_root.exists() else []

    def test_marker_lives_for_the_run_with_own_pid_and_blocks_old_profile_spawns(self):
        aid = self.spawn("worker")
        self.set_status(aid, "working")
        proc = self.popen_cli("switch-profile", "--root", ROOT_SID, "--config-dir", "", "--json",
                              "--working-timeout", "4", env=self.henv)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        self.wait_for_path(self.tree_marker())
        doc = json.loads(self.tree_marker().read_text(encoding="utf-8"))
        self.assertEqual((doc["root_session_id"], doc["target_config_dir"], doc["by_pid"]), (ROOT_SID, "", proc.pid))
        self.assertTrue(doc["by_pid_start"])
        dirs = self.agent_dirs()
        r = self.run_cli("spawn", "late", "--prompt", "x", env=self.henv)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("a profile switch of this session tree is in progress", r.stderr)
        self.assertIn("run this command again after the relaunch prompt", r.stderr)
        self.assertEqual(self.agent_dirs(), dirs)
        res = self.communicate(proc, timeout=90)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(self.tree_marker().exists())
        self.spawn("late")

    def test_hold_pid_keeps_marker_and_release_removes_it(self):
        sleeper = self.sleeper()
        r = self.switch("", "--hold-pid", str(sleeper.pid))
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = json.loads(self.tree_marker().read_text(encoding="utf-8"))
        self.assertEqual(doc["by_pid"], sleeper.pid)
        self.assertEqual(self.run_cli("spawn", "late", "--prompt", "x", env=self.henv).returncode, 2)
        on_target = self.herdr_env(CLAUDE_CODE_SESSION_ID=ROOT_SID, **FAST)
        on_target.pop("CLAUDE_CONFIG_DIR")
        self.spawn("on-target", env=on_target)
        r = self.run_cli("switch-profile", "--root", ROOT_SID, "--release", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.tree_marker().exists())
        self.spawn("late")

    def test_marker_of_a_dead_holder_does_not_block_spawn(self):
        sleeper = self.sleeper()
        self.assertEqual(self.switch("", "--hold-pid", str(sleeper.pid)).returncode, 0)
        sleeper.kill()
        sleeper.wait()
        self.assertTrue(self.tree_marker().exists())
        self.spawn("late")

    def test_corrupt_or_foreign_marker_does_not_block_spawn(self):
        self.tree_marker().parent.mkdir(parents=True, exist_ok=True)
        good = {"root_session_id": ROOT_SID, "target_config_dir": "", "started_at": iso_ago(0),
                "by_pid": os.getpid(), "by_pid_start": results.pid_start(os.getpid())}
        self.tree_marker().write_text(json.dumps(good), encoding="utf-8")
        self.assertEqual(self.run_cli("spawn", "late", "--prompt", "x", env=self.henv).returncode, 2)
        for text in ("{not json", json.dumps(dict(good, root_session_id="other")), json.dumps([1]),
                     json.dumps({k: v for k, v in good.items() if k != "by_pid_start"})):
            with self.subTest(text=text):
                self.tree_marker().write_text(text, encoding="utf-8")
                self.spawn("late")

    def test_sigterm_removes_agent_markers_and_tree_marker(self):
        aid = self.spawn("worker")
        self.set_status(aid, "working")
        proc = self.popen_cli("switch-profile", "--root", ROOT_SID, "--config-dir", "", "--json",
                              "--working-timeout", "60", env=self.henv)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        self.wait_for_path(self.agent_marker(aid))
        self.wait_for_path(self.tree_marker())
        proc.send_signal(signal.SIGTERM)
        res = self.communicate(proc, timeout=30)
        self.assertEqual(res.returncode, 143, res.stderr)
        self.assertFalse(self.agent_marker(aid).exists())
        self.assertFalse(self.tree_marker().exists())
        lock = open(self.state_dir / "restore.lock", "w")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_sigterm_with_hold_pid_keeps_tree_marker(self):
        aid = self.spawn("worker")
        self.set_status(aid, "working")
        sleeper = self.sleeper()
        proc = self.popen_cli("switch-profile", "--root", ROOT_SID, "--config-dir", "", "--json",
                              "--working-timeout", "60", "--hold-pid", str(sleeper.pid), env=self.henv)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        self.wait_for_path(self.agent_marker(aid))
        proc.send_signal(signal.SIGTERM)
        res = self.communicate(proc, timeout=30)
        self.assertEqual(res.returncode, 143, res.stderr)
        self.assertFalse(self.agent_marker(aid).exists())
        self.assertTrue(self.tree_marker().exists())


class InterruptedRelaunchTest(SwitchCase):
    def assert_interrupted(self, aid):
        failed = self.meta(aid)["switch_failed"]
        self.assertEqual(failed["error"], switch.INTERRUPTED)
        self.assertIsInstance(failed["at_ns"], int)
        self.assertEqual(failed["target_config_dir"], "")

    def assert_wait_is_switch_failed(self, aid):
        r = self.run_cli("wait", aid, "--json", env=self.henv, timeout=60)
        self.assertEqual(r.returncode, 5, r.stderr)
        doc = r.json()
        self.assertEqual(doc["status"], "dead")
        self.assertIn("relaunch on the target profile failed", doc["hint"])
        self.assertIn(switch.INTERRUPTED, doc["hint"])
        self.assertIn(f"claude --resume {self.meta(aid)['session_id']}", doc["hint"])
        self.assertIsNone(doc.get("closed_children"))

    def test_sigterm_while_the_old_claude_exits_marks_only_that_agent(self):
        orch = self.spawn("planner", "--kind", "planner")
        child = self.spawn("explore", "--kind", "readonly", env=self.agent_env(orch))
        later = self.spawn("worker")
        hit = self.root / "old-claude-got-sigterm"
        proc, _out = self.fake_claude(delay=120, hit=hit)
        self.set_pane(orch, claude_pid=proc.pid)
        sw = self.popen_cli("switch-profile", "--root", ROOT_SID, "--config-dir", "", "--json",
                            env=dict(self.henv, HERDR_AGENT_SWITCH_TERM_S="120"))
        self.addCleanup(lambda: sw.poll() is None and sw.kill())
        self.wait_for_path(hit, timeout=60)
        sw.send_signal(signal.SIGTERM)
        res = self.communicate(sw, timeout=30)
        self.assertEqual(res.returncode, 143, res.stderr)
        self.assert_interrupted(orch)
        child_meta = self.meta(child)
        self.assertIsNone(child_meta["switch_failed"])
        self.assertIsInstance(child_meta["relaunched_at_ns"], int)
        self.assertNotIn("switch_failed", self.meta(later))
        self.assertNotIn("relaunched_at_ns", self.meta(later))
        for aid in (orch, child, later):
            self.assertFalse(self.agent_marker(aid).exists())
        self.assertFalse(self.tree_marker().exists())
        child_tab = child_meta["tab_id"]
        self.kill_tab(orch)
        self.assert_wait_is_switch_failed(orch)
        self.assertTrue(self.tab_exists(child_tab))
        self.assertFalse(self.meta(child).get("closed"))

    def test_sigterm_inside_the_relaunch_marks_the_agent(self):
        first, second = self.spawn("worker"), self.spawn("worker")
        (self.agent_root / first / "result.json").unlink()
        old_tab = self.meta(first)["tab_id"]
        calls = []

        def relaunch(rec, pane, snap, logf, **kw):
            calls.append(rec["session_id"])
            self.kill_tab(first)
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(10)
            return "error"

        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        with mock.patch.dict(os.environ, self.henv, clear=True), \
                mock.patch.object(switch.restore, "relaunch", relaunch), self.assertRaises(SystemExit) as cm:
            switch.main(["switch-profile", "--root", ROOT_SID, "--config-dir", "", "--json"])
        self.assertEqual(cm.exception.code, 143)
        self.assertEqual(calls, [self.meta(first)["session_id"]])
        self.assertEqual(switch.INFLIGHT, {})
        self.assert_interrupted(first)
        self.assertNotIn("switch_failed", self.meta(second))
        self.assertFalse(self.agent_marker(first).exists())
        self.assertFalse(self.agent_marker(second).exists())
        self.assertFalse(self.tree_marker().exists())
        self.assertFalse(self.tab_exists(old_tab))
        self.assert_wait_is_switch_failed(first)


class RelaunchOutcomeTest(SwitchCase):
    def tab_creates(self, n):
        return [c for c in self.calls()[n:] if c["argv"][:2] == ["tab", "create"]]

    def unfinished_worker(self):
        aid = self.spawn("worker")
        (self.agent_root / aid / "result.json").unlink()
        return aid

    def test_target_error_falls_back_to_the_previous_profile(self):
        aid = self.unfinished_worker()
        before_rec, before_meta = self.launch_record(aid), self.meta(aid)
        tabs_before = set(self.fake_tabs())
        self.fake_set(agent_start_error_times=1)
        n = len(self.calls())
        r = self.switch(str(self.personal))
        self.assertEqual(r.returncode, 1, r.stderr)
        doc = r.json()
        self.assertEqual(doc["switched"], [])
        self.assertEqual(len(doc["failed"]), 1)
        entry = doc["failed"][0]
        self.assertEqual((entry["id"], entry["fallback"], entry["prompt"]), (aid, "previous profile", "sent"))
        self.assertNotIn("dead", entry)
        self.assertIn("relaunch on the target profile ended error", entry["error"])
        self.assertEqual(doc["live"], [aid])
        self.assertEqual(self.starts_since(n), [aid, aid])
        self.assertEqual(len(self.tab_creates(n)), 2)
        rec, meta = self.launch_record(aid), self.meta(aid)
        self.assertEqual(rec["env"], before_rec["env"])
        self.assertNotIn("CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG", rec["env"])
        self.assertEqual(rec.get("match_env"), before_rec.get("match_env"))
        self.assertEqual(rec["claude_config_dir"], before_rec["claude_config_dir"])
        self.assertEqual(meta["claude_config_dir"], before_meta["claude_config_dir"])
        self.assertEqual(self.fake_panes()[meta["pane_id"]]["env"]["CLAUDE_CONFIG_DIR"], str(self.work))
        self.assertEqual(set(self.fake_tabs()), tabs_before - {before_meta["tab_id"]} | {meta["tab_id"]})
        self.assertIsInstance(meta["relaunched_at_ns"], int)
        self.assertIn("relaunch_kept_result_ns", meta)
        self.assertIsNone(meta["relaunch_kept_result_ns"])
        self.assertIsNone(meta["pending_switch_prompt"])
        self.assertIsNone(meta["switch_failed"])
        self.assertGreater(meta["last_prompt_at_ns"], meta["relaunched_at_ns"])
        self.assertEqual(self.prompts_since(n, aid),
                         [results.SWITCH_PROMPTS["working"].format(target=str(self.work))])
        self.assertFalse(self.agent_marker(aid).exists())
        again = self.switch(str(self.personal), "--check")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual([e["id"] for e in again.json()["switched"]], [aid])

    def test_failed_fallback_marks_switch_failed_and_dead(self):
        aid = self.unfinished_worker()
        before_rec = self.launch_record(aid)
        self.fake_set(agent_start_error={"code": "boom", "message": "kaput"})
        n = len(self.calls())
        r = self.switch(str(self.personal))
        self.assertEqual(r.returncode, 1, r.stderr)
        doc = r.json()
        entry = doc["failed"][0]
        self.assertEqual((entry["id"], entry["dead"]), (aid, True))
        self.assertNotIn("fallback", entry)
        self.assertIn("relaunch on the previous profile ended error", entry["error"])
        self.assertEqual(doc["live"], [])
        self.assertEqual(self.starts_since(n), [aid, aid])
        meta = self.meta(aid)
        failed = meta["switch_failed"]
        self.assertEqual(failed["target_config_dir"], str(self.personal))
        self.assertIn("kaput", failed["error"])
        self.assertIsInstance(failed["at_ns"], int)
        self.assertNotIn("relaunched_at_ns", meta)
        self.assertEqual(self.launch_record(aid)["env"], before_rec["env"])
        self.assertEqual(meta["claude_config_dir"], str(self.work))
        self.assertFalse(self.agent_marker(aid).exists())
        again = self.switch(str(self.personal), "--check")
        self.assertEqual(again.json()["skipped"], [{"id": aid, "reason": "not running"}])

    def test_blocked_relaunch_keeps_tab_and_leaves_pending_prompt(self):
        aid = self.unfinished_worker()
        self.fake_set(start_blocked=True)
        n = len(self.calls())
        r = self.switch(str(self.personal))
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = r.json()
        self.assertEqual(doc["failed"], [])
        self.assertEqual([(e["id"], e["prompt"]) for e in doc["switched"]], [(aid, "pending (blocked on a dialog)")])
        self.assertEqual(doc["live"], [aid])
        self.assertEqual(self.starts_since(n), [aid])
        meta = self.meta(aid)
        self.assertTrue(self.tab_exists(meta["tab_id"]))
        self.assertEqual(meta["claude_config_dir"], str(self.personal))
        self.assertEqual(self.launch_record(aid)["env"]["CLAUDE_CONFIG_DIR"], str(self.personal))
        pending = meta["pending_switch_prompt"]
        self.assertEqual(pending["text"], results.SWITCH_PROMPTS["working"].format(target="personal"))
        self.assertIsInstance(pending["at_ns"], int)
        self.assertIsInstance(meta["relaunched_at_ns"], int)
        self.assertIn("relaunch_kept_result_ns", meta)
        self.assertIsNone(meta["relaunch_kept_result_ns"])
        self.assertIsNone(meta["switch_failed"])
        self.assertEqual(self.prompts_since(n, aid), [])

    def test_blocked_and_fallback_relaunches_keep_the_fresh_result_mark(self):
        for knob, outcome in (({"start_blocked": True}, "switched"), ({"agent_start_error_times": 1}, "failed")):
            with self.subTest(outcome=outcome):
                aid = self.spawn(f"done-{outcome}")
                result = json.loads((self.agent_root / aid / "result.json").read_text(encoding="utf-8"))
                written = result["written_at_ns"]
                self.assertGreater(written, self.meta(aid)["last_prompt_at_ns"])
                self.fake_set(**knob)
                n = len(self.calls())
                r = self.switch(str(self.personal))
                self.fake_set(start_blocked=False, agent_start_error_times=0)
                doc = r.json()
                entries = [e for e in doc[outcome] if e["id"] == aid]
                self.assertEqual([(e["state"], e.get("prompt")) for e in entries], [("finished", None)], doc)
                if outcome == "failed":
                    self.assertEqual(entries[0]["fallback"], "previous profile")
                self.assertIn(aid, doc["live"])
                meta = self.meta(aid)
                self.assertEqual(meta["relaunch_kept_result_ns"], written)
                self.assertGreater(meta["relaunched_at_ns"], written)
                self.assertIsNone(meta["pending_switch_prompt"])
                self.assertEqual(self.prompts_since(n, aid), [])

    def test_finished_agents_are_skipped(self):
        orch = self.spawn("planner", "--kind", "planner")
        self.assertEqual(self.done(orch, "rejected", self.write_file("r.md")).returncode, 0)
        worker = self.spawn("worker")
        self.assertEqual(self.run_cli("wait", worker, env=self.henv).returncode, 0)
        self.assertEqual(self.meta(worker)["status"], "done")
        live = self.spawn("other")
        n = len(self.calls())
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = r.json()
        self.assertCountEqual(doc["skipped"], [{"id": orch, "reason": "finished"},
                                               {"id": worker, "reason": "finished"}])
        self.assertEqual(doc["live"], [live])
        self.assertEqual(self.starts_since(n), [live])

    def test_skipped_on_target_counts_as_live(self):
        aid = self.spawn("worker", env=self.herdr_env(CLAUDE_CODE_SESSION_ID=ROOT_SID,
                                                     CLAUDE_CONFIG_DIR=str(self.personal), **FAST))
        r = self.switch(str(self.personal))
        self.assertEqual(r.json()["live"], [aid])
        self.kill_tab(aid)
        r = self.switch(str(self.personal))
        self.assertEqual(r.json()["skipped"], [{"id": aid, "reason": "not running"}])
        self.assertEqual(r.json()["live"], [])


class WaitUnderMarkerTest(SwitchCase):
    def test_parent_wait_survives_relaunch(self):
        self.fake_set(auto_result=False)
        aid = self.spawn("worker")
        self.fake_set(auto_result=True)
        waiter = self.popen_cli("wait", aid, "--json", env=self.henv)
        self.addCleanup(lambda: waiter.poll() is None and waiter.kill())
        time.sleep(1.5)
        r = self.switch("")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.json()["switched"][0]["state"], "working")
        res = self.communicate(waiter, timeout=60)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(PREFIX, res.json()["result"])
        self.assertEqual(res.json()["pane_id"], self.meta(aid)["pane_id"])
        self.assertEqual(self.meta(aid)["claude_config_dir"], "")

    def test_wait_does_not_return_dead_or_close_tree_under_marker(self):
        orch = self.spawn("planner", "--kind", "planner")
        child = self.spawn("explore", "--kind", "readonly", env=self.agent_env(orch))
        child_tab = self.meta(child)["tab_id"]
        self.marker(orch)
        self.kill_tab(orch)
        waiter = self.popen_cli("wait", orch, env=self.henv)
        self.addCleanup(lambda: waiter.poll() is None and waiter.kill())
        time.sleep(3)
        self.assertIsNone(waiter.poll())
        self.assertTrue(self.tab_exists(child_tab))
        (self.agent_root / orch / "switching.json").unlink()
        res = self.communicate(waiter, timeout=30)
        self.assertEqual(res.returncode, 5, res.stderr)
        self.assertFalse(self.tab_exists(child_tab))

    def test_stale_marker_is_ignored(self):
        self.fake_set(auto_result=False)
        aid = self.spawn("worker")
        self.marker(aid, started_at=iso_ago(11 * 60))
        self.kill_tab(aid)
        r = self.run_cli("wait", aid, env=self.henv, timeout=30)
        self.assertEqual(r.returncode, 5, r.stderr)

    def test_send_under_marker_is_busy_not_dead(self):
        aid = self.spawn("worker")
        self.marker(aid)
        self.kill_tab(aid)
        r = self.run_cli("send", aid, "--prompt", "x", "--json", env=self.henv)
        self.assertNotEqual(r.returncode, 5, r.stderr)
        self.assertNotEqual(self.meta(aid)["status"], "dead")


class GcUnderMarkerTest(SwitchCase):
    def test_gc_keeps_marked_agent_dir(self):
        marked, plain = self.spawn("marked"), self.spawn("plain")
        self.marker(marked)
        self.kill_tab(marked)
        self.kill_tab(plain)
        for aid in (marked, plain):
            meta = self.meta(aid)
            meta["updated_at"] = 0
            (self.agent_root / aid / "meta.json").write_text(json.dumps(meta))
        r = self.run_cli("gc", "--older-than", "0", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.agent_root / marked).is_dir())
        self.assertFalse((self.agent_root / plain).exists())

    def test_close_idle_skips_marked_agent(self):
        aid = self.spawn("worker")
        self.marker(aid)
        meta = self.meta(aid)
        meta["updated_at"] = 0
        (self.agent_root / aid / "meta.json").write_text(json.dumps(meta))
        r = self.run_cli("gc", "--older-than", "0", "--close-idle", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.tab_exists(meta["tab_id"]))

    def test_orphan_sweep_skips_switching_agents(self):
        orch = self.spawn("planner", "--kind", "planner")
        child = self.spawn("explore", "--kind", "readonly", env=self.agent_env(orch))
        child_tab = self.meta(child)["tab_id"]
        self.marker(orch)
        self.kill_tab(orch)
        r = self.run_cli("gc", "--orphans", "--older-than", "1000", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.tab_exists(child_tab))
        (self.agent_root / orch / "switching.json").unlink()
        self.marker(child)
        r = self.run_cli("gc", "--orphans", "--older-than", "1000", env=self.henv)
        self.assertTrue(self.tab_exists(child_tab))
        (self.agent_root / child / "switching.json").unlink()
        r = self.run_cli("gc", "--orphans", "--older-than", "1000", env=self.henv)
        self.assertFalse(self.tab_exists(child_tab))


class MarkerUnitTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="herdr-switch-unit-")))
        self.addCleanup(shutil.rmtree, self.dir, True)
        env = mock.patch.dict(os.environ, {"HERDR_AGENT_ROOT": str(self.dir)})
        env.start()
        self.addCleanup(env.stop)
        (self.dir / "a1").mkdir()

    def write(self, **doc):
        (self.dir / "a1" / results.SWITCH_FILE).write_text(json.dumps(doc))

    def test_switching(self):
        self.assertFalse(results.switching("a1"))
        results.write_switching("a1", "")
        self.assertTrue(results.switching("a1"))
        self.write(target_config_dir="", started_at=iso_ago(9 * 60), by_pid=os.getpid())
        self.assertTrue(results.switching("a1"))
        self.write(target_config_dir="", started_at=iso_ago(11 * 60), by_pid=os.getpid())
        self.assertFalse(results.switching("a1"))
        dead = subprocess.Popen(["true"])
        dead.wait()
        self.write(target_config_dir="", started_at=iso_ago(0), by_pid=dead.pid)
        self.assertFalse(results.switching("a1"))
        results.clear_switching("a1")
        self.assertFalse(results.switching("a1"))

    def test_update_meta_keeps_fresh_pane(self):
        (self.dir / "a1" / "meta.json").write_text(json.dumps(
            {"id": "a1", "pane_id": "new", "tab_id": "t-new", "claude_config_dir": "", "restored_count": 1}))
        meta = {"id": "a1", "pane_id": "old", "tab_id": "t-old", "claude_config_dir": "/work", "status": "working"}
        waiting.set_meta(meta, status="done")
        disk = json.loads((self.dir / "a1" / "meta.json").read_text())
        self.assertEqual((disk["pane_id"], disk["tab_id"], disk["claude_config_dir"]), ("new", "t-new", ""))
        self.assertEqual(disk["status"], "done")
        self.assertEqual(disk["restored_count"], 1)
        self.assertEqual(meta["pane_id"], "new")


class TreeMarkerUnitTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="herdr-tree-unit-")))
        self.addCleanup(shutil.rmtree, self.dir, True)
        env = mock.patch.dict(os.environ, {"HERDR_AGENTS_STATE_DIR": str(self.dir / "state"),
                                           "HERDR_AGENT_ROOT": str(self.dir / "agents")})
        env.start()
        self.addCleanup(env.stop)

    def path(self):
        return self.dir / "state" / "switching" / f"{ROOT_SID}.json"

    def doc(self):
        return json.loads(self.path().read_text(encoding="utf-8"))

    def test_valid_marker_round_trip(self):
        self.assertIsNone(results.tree_switching(ROOT_SID))
        results.write_tree_switching(ROOT_SID, "/p", os.getpid())
        doc = results.tree_switching(ROOT_SID)
        self.assertEqual((doc["root_session_id"], doc["target_config_dir"], doc["by_pid"]),
                         (ROOT_SID, "/p", os.getpid()))
        self.assertEqual(doc["by_pid_start"], results.pid_start(os.getpid()))
        dt.datetime.fromisoformat(doc["started_at"])
        results.clear_tree_switching(ROOT_SID)
        self.assertFalse(self.path().exists())
        results.clear_tree_switching(ROOT_SID)

    def test_invalid_markers(self):
        results.write_tree_switching(ROOT_SID, "", os.getpid())
        good = self.doc()
        dead = subprocess.Popen(["true"])
        dead.wait()
        cases = {
            "dead pid": dict(good, by_pid=dead.pid, by_pid_start=None),
            "reused pid": dict(good, by_pid_start="Mon Jan  1 00:00:00 2001"),
            "stale": dict(good, started_at=iso_ago(results.TREE_SWITCH_STALE_S + 60)),
            "other root": dict(good, root_session_id="other"),
            "bad pid": dict(good, by_pid="x"),
            "no start key": {k: v for k, v in good.items() if k != "by_pid_start"},
        }
        for name, doc in cases.items():
            with self.subTest(name):
                self.path().write_text(json.dumps(doc), encoding="utf-8")
                self.assertIsNone(results.tree_switching(ROOT_SID))
        for text in ("{not json", "[]", ""):
            with self.subTest(text=text):
                self.path().write_text(text, encoding="utf-8")
                self.assertIsNone(results.tree_switching(ROOT_SID))
        self.path().write_text(json.dumps(dict(good, started_at=iso_ago(results.TREE_SWITCH_STALE_S - 60))))
        self.assertIsNotNone(results.tree_switching(ROOT_SID))

    def test_root_id_cannot_escape_the_marker_dir(self):
        results.write_tree_switching("../../x", "", os.getpid())
        self.assertEqual([p.name for p in (self.dir / "state" / "switching").iterdir()], ["_.._x.json"])
        self.assertIsNotNone(results.tree_switching("../../x"))
        self.assertIsNone(results.tree_switching(".._.._x"))

    def test_take_meta_field_returns_the_value_once(self):
        d = self.dir / "agents" / "a1"
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps({"id": "a1", "status": "idle",
                                                 "pending_switch_prompt": {"text": "t", "at_ns": 1}}))
        self.assertEqual(results.take_meta_field("a1", "pending_switch_prompt"), {"text": "t", "at_ns": 1})
        disk = json.loads((d / "meta.json").read_text())
        self.assertIn("pending_switch_prompt", disk)
        self.assertIsNone(disk["pending_switch_prompt"])
        self.assertEqual(disk["status"], "idle")
        self.assertIsNone(results.take_meta_field("a1", "pending_switch_prompt"))
        self.assertIsNone(results.take_meta_field("a1", "missing"))
        self.assertIsNone(results.take_meta_field("nope", "pending_switch_prompt"))

    def test_take_meta_field_concurrent_takers_get_it_once(self):
        d = self.dir / "agents" / "a1"
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps({"id": "a1", "pending_switch_prompt": {"text": "t", "at_ns": 1}}))
        got = []
        threads = [threading.Thread(target=lambda: got.append(results.take_meta_field("a1", "pending_switch_prompt")))
                   for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([g for g in got if g is not None], [{"text": "t", "at_ns": 1}])


class SettleStateUnitTest(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"HERDR_AGENT_SWITCH_POLL_S": "0.02", "HERDR_AGENT_SWITCH_UNKNOWN_S": "0.3",
                                           "HERDR_AGENT_SWITCH_WORKING_S": "30",
                                           "HERDR_AGENT_SWITCH_BLOCKED_S": "30"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(switch.OVERRIDES.clear)

    def settle(self, states):
        seq = iter(states)
        last = [None]

        def state(_aid):
            last[0] = next(seq, last[0])
            return last[0]
        start = time.monotonic()
        with mock.patch.object(switch, "agent_state", side_effect=state):
            result = switch.settle_state("a1")
        return result, time.monotonic() - start

    def test_unknown_waits_only_its_own_limit(self):
        switch.OVERRIDES["working"] = 100.0
        result, took = self.settle(["unknown"])
        self.assertEqual(result, "idle")
        self.assertGreaterEqual(took, 0.3)
        self.assertLess(took, 3)

    def test_unknown_that_turns_working_waits_for_the_turn(self):
        result, took = self.settle(["unknown", "unknown", "working", "working", "idle"])
        self.assertEqual(result, "idle")
        self.assertLess(took, 3)

    def test_working_timeout_override(self):
        switch.OVERRIDES["working"] = 0.2
        result, took = self.settle(["working"])
        self.assertEqual(result, "working")
        self.assertLess(took, 3)

    def test_gone_agent(self):
        self.assertEqual(self.settle(["unknown", None])[0], None)


class MetaConfigDirTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="herdr-switch-cfg-")))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.home = self.dir / "home"
        self.work = self.dir / "work"
        env = mock.patch.dict(os.environ, {"HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.work)})
        env.start()
        self.addCleanup(env.stop)

    def write_turn(self, base):
        d = base / "projects" / "-x"
        d.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        (d / "sid-1.jsonl").write_text(json.dumps({"type": "user", "timestamp": ts, "message": {}}) + "\n")

    def test_empty_means_default_profile_and_absent_key_falls_back_to_env(self):
        self.assertEqual(results.meta_config_dir({"claude_config_dir": ""}), "")
        self.assertEqual(results.meta_config_dir({"claude_config_dir": "/p"}), "/p")
        self.assertEqual(results.meta_config_dir({}), str(self.work))
        with mock.patch.dict(os.environ):
            del os.environ["CLAUDE_CONFIG_DIR"]
            self.assertEqual(results.meta_config_dir({}), "")

    def test_user_turn_is_read_from_the_default_profile_for_empty_config_dir(self):
        since = time.time_ns() - 5 * 10**9
        self.write_turn(self.home / ".claude")
        self.assertTrue(spawn.transcript_has_user_turn({"session_id": "sid-1", "claude_config_dir": ""}, since))
        self.assertFalse(spawn.transcript_has_user_turn({"session_id": "sid-1"}, since))
        self.write_turn(self.work)
        self.assertTrue(spawn.transcript_has_user_turn({"session_id": "sid-1"}, since))

    def test_press_enter_looks_up_the_default_profile_for_empty_config_dir(self):
        meta = {"id": "a1", "session_id": "sid-1", "claude_config_dir": "", "last_prompt_at_ns": 0}
        with mock.patch.object(spawn, "turn_started", return_value=False), \
                mock.patch.object(spawn, "agent_status", return_value="blocked"), \
                mock.patch.object(spawn, "transcript_path_for", return_value=None) as lookup, \
                mock.patch.object(spawn, "log") as log:
            self.assertTrue(spawn.press_enter_until_started(meta, "hi", [0.01]))
        lookup.assert_called_once_with("sid-1", "")
        self.assertIn("~/.claude", log.call_args[0][0])


class TrustProfileTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="herdr-switch-trust-")))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.profile = self.dir / "profile"
        self.profile.mkdir()
        self.parent = self.dir / "code"
        self.repo = self.parent / "repo"
        (self.repo / "sub").mkdir(parents=True)

    def projects(self, entries, config=None):
        (config or self.profile / ".claude.json").write_text(json.dumps(
            {"projects": {str(k): {"hasTrustDialogAccepted": v} for k, v in entries.items()}}))

    def trusted(self, path):
        return trust.is_trusted(str(path), config_dir=str(self.profile))

    def test_parent_walk_and_false_entries(self):
        self.projects({self.parent: True, self.repo: False})
        self.assertTrue(self.trusted(self.repo / "sub"))
        self.assertTrue(self.trusted(self.repo))
        self.projects({self.repo: False})
        self.assertFalse(self.trusted(self.repo))

    def test_git_toplevel_does_not_stop_the_walk(self):
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.projects({self.parent: True})
        self.assertTrue(self.trusted(self.repo / "sub"))

    def test_mcp_preapproval_needs_own_entry(self):
        self.projects({self.parent: True})
        local = self.repo / ".claude" / "settings.local.json"
        local.parent.mkdir()
        for settings in ({"enableAllProjectMcpServers": True}, {"enabledMcpjsonServers": ["context7"]}):
            with self.subTest(settings=settings):
                local.write_text(json.dumps(settings))
                self.assertFalse(self.trusted(self.repo))
        local.write_text(json.dumps({"enableAllProjectMcpServers": False, "enabledMcpjsonServers": []}))
        self.assertTrue(self.trusted(self.repo))
        local.unlink()
        (self.repo / ".mcp.json").write_text("{}")
        self.assertFalse(self.trusted(self.repo))
        self.assertTrue(self.trusted(self.repo / "sub"))
        self.projects({self.parent: True, self.repo: True})
        self.assertTrue(self.trusted(self.repo))

    def test_missing_config_is_untrusted(self):
        self.assertFalse(self.trusted(self.repo))

    def test_default_profile_reads_home(self):
        home = self.dir / "home"
        home.mkdir()
        self.projects({self.repo: True}, config=home / ".claude.json")
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            self.assertTrue(trust.is_trusted(str(self.repo), config_dir=""))
            self.assertFalse(trust.is_trusted(str(self.parent), config_dir=""))


if __name__ == "__main__":
    unittest.main()
