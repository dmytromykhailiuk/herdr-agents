import json
import os
import subprocess
import sys
import time
import unittest

from _base import FAKES, LIB
from test_switch_profile import ROOT_SID, SwitchCase, iso_ago

sys.path.insert(0, str(LIB))

from herdragent import results  # noqa: E402

SHORT_SUBMIT = {"HERDR_AGENT_SUBMIT_DELAYS": "1"}


class SwitchProfileFlowTest(SwitchCase):
    def tree(self):
        orch = self.spawn("planner", "--kind", "planner")
        self.fake_set(auto_result=False)
        child = self.spawn("explore", "--kind", "readonly", env=self.agent_env(orch))
        return orch, child

    def waiter(self, *args, env):
        proc = self.popen_cli("wait", *args, env=env)

        def stop():
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=10)
        self.addCleanup(stop)
        return proc

    def switch_cli(self, env):
        return self.run_cli("switch-profile", "--root", ROOT_SID, "--config-dir", "", "--target-name", "personal",
                            "--json", env=env, timeout=60)

    def fake_herdr(self, *args):
        r = subprocess.run([str(FAKES / "herdr"), *args], env=self.henv, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)

    def assert_alive(self, proc):
        if proc.poll() is not None:
            out, err = proc.communicate()
            self.fail(f"wait exited {proc.returncode}: {out} {err}")

    def test_parent_waits_survive_tree_switch(self):
        orch, child = self.tree()
        orch_env = self.agent_env(orch)
        self.assertTrue((self.agent_root / orch / "result.json").exists())
        old_panes = {a: self.meta(a)["pane_id"] for a in (orch, child)}
        self.assertEqual(self.env_of(child)["CLAUDE_CONFIG_DIR"], str(self.work))
        wait_orch = self.waiter(orch, "--json", env=self.henv)
        wait_child = self.waiter(child, "--json", env=orch_env)
        time.sleep(1.5)
        self.assert_alive(wait_orch)
        self.assert_alive(wait_child)
        n = len(self.calls())
        n_mut = len(self.fake_calls(mutating=True))

        r = self.switch_cli(dict(self.henv, **SHORT_SUBMIT))

        self.assertEqual(r.returncode, 0, r.stderr)
        doc = r.json()
        self.assertEqual(doc["failed"], [])
        self.assertEqual([e["id"] for e in doc["switched"]], [child, orch])
        self.assertEqual({e["id"]: e["state"] for e in doc["switched"]}, {child: "working", orch: "idle"})
        mutating = self.fake_calls(mutating=True)[n_mut:]
        self.assertEqual([c[2] for c in mutating if c[:2] == ["agent", "start"]], [child, orch])
        self.assertEqual(self.prompts_since(n, child), [results.SWITCH_PROMPTS["working"].format(target="personal")])
        self.assertEqual(self.prompts_since(n, orch), [results.SWITCH_PROMPTS["idle"].format(target="personal")])
        new_tabs = set()
        for aid in (orch, child):
            meta, rec = self.meta(aid), self.launch_record(aid)
            self.assertNotEqual(meta["pane_id"], old_panes[aid])
            self.assertIn(meta["pane_id"], self.fake_panes())
            self.assertFalse(meta.get("claude_config_dir"))
            self.assertFalse(rec.get("claude_config_dir"))
            self.assertNotIn("CLAUDE_CONFIG_DIR", rec["env"])
            self.assertEqual(rec["env"]["CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG"], "1")
            self.assertNotIn("CLAUDE_CONFIG_DIR", self.env_of(aid))
            self.assertFalse((self.agent_root / aid / "switching.json").exists())
            new_tabs.add(meta["tab_id"])
        self.assertEqual(self.meta(child)["parent_agent_id"], orch)
        closed = [c[2] for c in mutating if c[:2] == ["tab", "close"]]
        self.assertFalse(new_tabs & set(closed), closed)

        time.sleep(2.5)
        self.assert_alive(wait_orch)
        self.assert_alive(wait_child)
        for tab in new_tabs:
            self.assertTrue(self.tab_exists(tab))

        self.fake_set(auto_result=True)
        self.fake_herdr("agent", "prompt", child, "child finished")
        res_child = self.communicate(wait_child, timeout=40)
        self.assertEqual(res_child.returncode, 0, res_child.stderr)
        self.assertIn("child finished", res_child.json()["result"])
        self.assertEqual(res_child.json()["pane_id"], self.meta(child)["pane_id"])
        self.assert_alive(wait_orch)

        d = self.done(orch, "rejected", self.write_file("r.md"))
        self.assertEqual(d.returncode, 0, d.stderr)
        res_orch = self.communicate(wait_orch, timeout=40)
        self.assertEqual(res_orch.returncode, 0, res_orch.stderr)
        self.assertEqual(res_orch.json()["status"], "rejected")
        for aid in (orch, child):
            self.assertFalse(self.meta(aid).get("claude_config_dir"))
            self.assertIn(self.meta(aid)["pane_id"], self.fake_panes())

    def test_relaunch_prompt_is_confirmed_from_the_target_profile_transcript(self):
        self.fake_set(auto_result=False)
        aid = self.spawn("worker")
        self.assertEqual(self.env_of(aid)["CLAUDE_CONFIG_DIR"], str(self.work))
        n = len(self.calls())
        n_all = len(self.fake_calls())
        started = time.monotonic()
        r = self.switch_cli(dict(self.henv, HERDR_AGENT_SUBMIT_DELAYS="30"))
        elapsed = time.monotonic() - started
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.json()["switched"][0]["prompt"], "sent")
        sid = self.meta(aid)["session_id"]
        self.assertTrue(list((self.home / ".claude" / "projects").glob(f"*/{sid}.jsonl")))
        self.assertEqual(len(self.prompts_since(n, aid)), 1)
        after = self.fake_calls()[n_all:]
        idx = max(i for i, c in enumerate(after) if c[:3] == ["agent", "prompt", aid])
        retries = [c for c in after[idx + 1:] if c[:2] in (["agent", "send-keys"], ["pane", "send-keys"])]
        self.assertEqual(retries, [], "the prompt was re-submitted because its user turn was not found")
        self.assertLess(elapsed, 20, "the user turn of the relaunch prompt was looked up under the caller's "
                                     "CLAUDE_CONFIG_DIR, not the default profile the agent now runs on")

    def test_stale_marker_does_not_protect_wait(self):
        orch, child = self.tree()
        child_tab = self.meta(child)["tab_id"]
        (self.agent_root / orch / "switching.json").write_text(json.dumps(
            {"target_config_dir": "", "started_at": iso_ago(11 * 60), "by_pid": os.getpid()}))
        self.assertFalse(results.switching(orch))
        self.kill_tab(orch)
        r = self.run_cli("wait", orch, env=self.henv, timeout=40)
        self.assertEqual(r.returncode, 5, r.stderr)
        self.assertFalse(self.tab_exists(child_tab))
        self.assertEqual(self.meta(child)["closed_by"], f"cascade:{orch}")


if __name__ == "__main__":
    unittest.main()
