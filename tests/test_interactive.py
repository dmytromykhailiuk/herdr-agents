import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

from _base import LIB
from _t1base import VALID_PLAN, T1TestCase


class InteractiveSpawnTest(T1TestCase):
    def test_orchestrator_kind_is_interactive_with_env_and_meta(self):
        aid = self.spawn("planner", "--kind", "planner", "--task", "My Task")
        meta = self.meta(aid)
        self.assertEqual(meta["kind"], "planner")
        self.assertTrue(meta["interactive"])
        self.assertIsNone(meta["parent_agent_id"])
        self.assertEqual(meta["parent_tab_id"], "w1:t1")
        expected = os.path.join(str(self.root), ".agent-session", "sess-root", "my-task")
        self.assertEqual(meta["artifacts_dir"], expected)
        self.assertTrue(os.path.isdir(expected))
        env = self.env_of(aid)
        self.assertEqual(env["HERDR_AGENT_KIND"], "planner")
        self.assertEqual(env["HERDR_AGENT_INTERACTIVE"], "1")
        self.assertEqual(env["HERDR_ARTIFACTS_DIR"], expected)
        self.assertNotIn("HERDR_AGENT_PARENT_ID", env)
        start = next(c for c in self.fake_calls() if c[:2] == ["agent", "start"])
        args = start[start.index("--") + 1:]
        prompt = args[args.index("--append-system-prompt") + 1]
        self.assertIn("done --status", prompt)
        self.assertEqual(args[args.index("--disallowedTools") + 1], "Edit,NotebookEdit")

    def test_descendants_inherit_artifacts_and_parent_id(self):
        aid = self.spawn("planner", "--kind", "planner")
        child = self.spawn("explore", "--kind", "readonly", env=self.agent_env(aid))
        env = self.env_of(child)
        self.assertEqual(env["HERDR_ARTIFACTS_DIR"], self.meta(aid)["artifacts_dir"])
        self.assertEqual(env["HERDR_AGENT_PARENT_ID"], aid)
        self.assertEqual(env["HERDR_AGENT_KIND"], "readonly")
        self.assertNotIn("HERDR_AGENT_INTERACTIVE", env)
        self.assertEqual(self.meta(child)["depth"], 2)

    def test_default_task_slug_is_agent_id(self):
        aid = self.spawn("research", "--kind", "research")
        self.assertTrue(self.meta(aid)["artifacts_dir"].endswith(os.path.join("sess-root", aid)))

    def test_artifacts_dir_option(self):
        target = self.root / ".agent-session" / "sess-root" / "reuse"
        aid = self.spawn("planner", "--kind", "planner", "--artifacts-dir", str(target))
        self.assertEqual(self.meta(aid)["artifacts_dir"], str(target))
        r = self.run_cli("spawn", "planner", "--kind", "planner", "--prompt", "x",
                         "--artifacts-dir", str(self.root / "elsewhere"), env=self.henv)
        self.assertEqual(r.returncode, 2)
        self.assertIn(".agent-session", r.stderr)

    def test_non_interactive_worker_has_no_artifacts(self):
        aid = self.spawn("worker")
        meta = self.meta(aid)
        self.assertFalse(meta["interactive"])
        self.assertIsNone(meta["artifacts_dir"])
        self.assertNotIn("HERDR_ARTIFACTS_DIR", self.env_of(aid))


class WaitInteractiveTest(T1TestCase):
    def test_result_md_idle_and_blocked_do_not_return(self):
        aid = self.spawn("planner", "--kind", "planner")
        self.assertTrue((self.agent_root / aid / "result.md").exists())
        r = self.run_cli("wait", aid, "--timeout", "3", env=self.henv)
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertEqual(r.stdout, "")
        self.set_status(aid, "blocked")
        r = self.run_cli("wait", aid, "--timeout", "3", env=self.henv)
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertNotIn("blocked", r.stdout)

    def test_done_returns_only_status_and_paths(self):
        aid = self.spawn("research", "--kind", "research")
        report = self.write_file("report.md", "secret contents\n")
        r = self.done(aid, "done", report, f"extra={report}")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("The tab will be closed by the parent agent", r.stdout)
        tab = self.meta(aid)["tab_id"]
        r = self.run_cli("wait", aid, "--close", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = json.loads(r.stdout)
        self.assertEqual(doc, {"status": "done", "result_file": report, "paths": {"extra": report}})
        self.assertNotIn("secret", r.stdout)
        self.assertEqual(len(r.stdout.strip().splitlines()), 1)
        self.assertFalse(self.tab_exists(tab))
        self.assertFalse((self.agent_root / aid).exists())

    def test_done_with_json_is_one_object(self):
        aid = self.spawn("research", "--kind", "research")
        report = self.write_file("report.md", "secret contents\n")
        self.assertEqual(self.done(aid, "done", report, f"extra={report}").returncode, 0)
        r = self.run_cli("wait", aid, "--json", "--close", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = json.loads(r.stdout)
        self.assertEqual(doc["id"], aid)
        self.assertEqual(doc["status"], "done")
        self.assertEqual(doc["result_file"], report)
        self.assertEqual(doc["paths"], {"extra": report})
        self.assertNotIn("done", doc)
        self.assertNotIn("secret", r.stdout)

    def test_run_interactive_waits_for_done(self):
        proc = self.popen_cli("run", "research", "--kind", "research", "--prompt", "q")
        aid = self.wait_for_agent("research-")
        report = self.write_file("r.md")
        self.assertEqual(self.done(aid, "done", report).returncode, 0)
        r = self.communicate(proc)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["status"], "done")
        self.assertIn("done_status=done", r.stderr)

    def test_stale_done_is_ignored_after_send(self):
        aid = self.spawn("research", "--kind", "research")
        report = self.write_file("r.md")
        self.assertEqual(self.done(aid, "done", report).returncode, 0)
        r = self.run_cli("send", aid, "--prompt", "more", "--wait", "--timeout", "3", env=self.henv)
        self.assertEqual(r.returncode, 4, r.stderr)

    def test_dead_agent_exit_5(self):
        aid = self.spawn("research", "--kind", "research")
        self.kill_tab(aid)
        r = self.run_cli("wait", aid, env=self.henv)
        self.assertEqual(r.returncode, 5, r.stderr)

    def test_api_error_one_continue_then_exit_7(self):
        self.fake_set(api_error_first_turn=True)
        aid = self.spawn("research", "--kind", "research")
        r = self.run_cli("wait", aid, "--timeout", "20", env=self.henv)
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertIn("automatic continue", r.stderr)
        prompts = [c for c in self.fake_calls() if c[:2] == ["agent", "prompt"]]
        self.assertEqual(len(prompts), 2)

    def test_api_error_twice_exit_7_tab_kept(self):
        aid = self.spawn("research", "--kind", "research")
        self.fake_set(auto_result=False)
        pane_id = self.meta(aid)["pane_id"]
        tpath = self.claude_dir / "projects" / "-fake" / f"{self.meta(aid)['session_id']}.jsonl"
        entry = {"type": "assistant", "isApiErrorMessage": True, "timestamp": "2099-01-01T00:00:00.000Z",
                 "message": {"role": "assistant", "model": "<synthetic>",
                             "content": [{"type": "text", "text": "API Error: 529"}]}}
        with open(tpath, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        (self.agent_root / aid / "result.json").unlink()
        proc = self.popen_cli("wait", aid, "--timeout", "40")
        deadline = time.monotonic() + 30
        while len([c for c in self.fake_calls() if c[:2] == ["agent", "prompt"]]) < 2:
            self.assertLess(time.monotonic(), deadline, "no automatic continue")
            time.sleep(0.3)
        self.set_status(aid, "idle")
        r = self.communicate(proc)
        self.assertEqual(r.returncode, 7, r.stderr)
        self.assertIn(pane_id, self.fake_panes())
        self.assertEqual(self.meta(aid)["status"], "api_error")


class DoneCommandTest(T1TestCase):
    def test_outside_agent_tab(self):
        r = self.run_cli("done", "--status", "done", "--result-file", self.write_file("x.md"), env=self.henv)
        self.assertEqual(r.returncode, 2)
        self.assertIn("HERDR_AGENT_DIR", r.stderr)

    def test_non_interactive_agent(self):
        aid = self.spawn("worker")
        r = self.done(aid, "done", self.write_file("x.md"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("not interactive", r.stderr)

    def test_rejections(self):
        aid = self.spawn("research", "--kind", "research")
        good = self.write_file("x.md")
        inside = self.agent_root / aid / "res.md"
        inside.write_text("x", encoding="utf-8")
        cases = (
            (("approved", good), "not allowed for kind research"),
            (("done", "x.md"), "absolute"),
            (("done", str(self.root / "missing.md")), "does not exist"),
            (("done", str(inside)), "state directory"),
            (("done", good, "bad name=/x"), "invalid --path"),
            (("done", good, f"p={self.root}/nope"), "does not exist"),
        )
        for (status, path, *paths), needle in cases:
            with self.subTest(needle=needle, path=path):
                r = self.done(aid, status, path, *paths)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn(needle, r.stderr)
        self.assertFalse((self.agent_root / aid / "done.json").exists())

    def test_planner_approved_checks_format(self):
        aid = self.spawn("planner", "--kind", "planner")
        bad = self.write_file("plan-bad.md", "# Plan\n\n## Context\nx\n")
        r = self.done(aid, "approved", bad)
        self.assertEqual(r.returncode, 2)
        self.assertIn("Decisions", r.stderr)
        good = self.write_file("plan.md", VALID_PLAN)
        summary = self.write_file("summary.md")
        r = self.done(aid, "approved", summary, f"plan={bad}")
        self.assertEqual(r.returncode, 2)
        r = self.done(aid, "approved", summary, f"plan={good}")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.done(aid, "rejected", bad).returncode, 0)

    def test_verify_fixes_needed_checks_format(self):
        aid = self.spawn("verify", "--kind", "verify")
        r = self.done(aid, "fixes_needed", self.write_file("fix-tasks-1.md", "# Fix\n"))
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.done(aid, "passed", self.write_file("v.md")).returncode, 0)

    def test_done_json_contents(self):
        aid = self.spawn("research", "--kind", "research")
        report = self.write_file("r.md")
        self.assertEqual(self.done(aid, "done", report).returncode, 0)
        doc = json.loads((self.agent_root / aid / "done.json").read_text(encoding="utf-8"))
        self.assertEqual(set(doc), set(DONE_RECORD_KEYS))
        self.assertEqual(doc["session_id"], self.meta(aid)["session_id"])


DONE_RECORD_KEYS = ("schema", "agent_id", "kind", "role", "agent", "status", "result_file", "paths", "at_ns",
                    "session_id", "parent_session_id", "root_session_id", "parent_agent_id", "depth", "cwd",
                    "artifacts_dir", "model", "effort", "herdr_socket")


class DurableDoneRecordTest(T1TestCase):
    def records(self, aid, meta):
        return [self.agent_root / aid / "done.json",
                Path(meta["artifacts_dir"]) / "done" / f"{aid}.json",
                self.state_dir / "done" / "sess-root" / f"{aid}.json"]

    def test_three_identical_records_with_schema(self):
        aid = self.spawn("planner", "--kind", "planner", "--agent", "herdr-agents:planner-orchestrator",
                         "--model", "opus", "--effort", "high", "--task", "calc")
        meta = self.meta(aid)
        plan = self.write_file("plan.md", VALID_PLAN)
        self.assertEqual(self.done(aid, "approved", plan, f"plan={plan}").returncode, 0)
        paths = self.records(aid, meta)
        docs = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
        self.assertEqual(docs[0], docs[1])
        self.assertEqual(docs[0], docs[2])
        doc = docs[0]
        self.assertEqual(set(doc), set(DONE_RECORD_KEYS))
        self.assertEqual(doc["schema"], 1)
        self.assertEqual((doc["agent_id"], doc["kind"], doc["role"], doc["agent"]),
                         (aid, "planner", "planner", "herdr-agents:planner-orchestrator"))
        self.assertEqual((doc["status"], doc["result_file"], doc["paths"]), ("approved", plan, {"plan": plan}))
        self.assertEqual((doc["session_id"], doc["parent_session_id"], doc["root_session_id"]),
                         (meta["session_id"], "sess-root", "sess-root"))
        self.assertEqual((doc["parent_agent_id"], doc["depth"], doc["cwd"], doc["artifacts_dir"]),
                         (None, 1, meta["cwd"], meta["artifacts_dir"]))
        self.assertEqual((doc["model"], doc["effort"]), ("opus", "high"))
        self.assertIsInstance(doc["at_ns"], int)
        for p in paths:
            self.assertEqual(oct(p.stat().st_mode & 0o777), "0o644")

    def test_records_survive_close(self):
        aid = self.spawn("research", "--kind", "research")
        meta = self.meta(aid)
        self.assertEqual(self.done(aid, "done", self.write_file("r.md")).returncode, 0)
        r = self.run_cli("wait", aid, "--close", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        first, *durable = self.records(aid, meta)
        self.assertFalse(first.exists())
        for p in durable:
            self.assertEqual(json.loads(p.read_text(encoding="utf-8"))["status"], "done")

    def test_child_record_names_its_parent(self):
        planner = self.spawn("planner", "--kind", "planner")
        child = self.spawn("research", "--kind", "research", env=self.agent_env(planner))
        self.assertEqual(self.done(child, "done", self.write_file("c.md")).returncode, 0)
        doc = json.loads((self.state_dir / "done" / "sess-root" / f"{child}.json").read_text(encoding="utf-8"))
        self.assertEqual((doc["parent_agent_id"], doc["depth"], doc["root_session_id"]), (planner, 2, "sess-root"))
        self.assertEqual(doc["parent_session_id"], self.meta(planner)["session_id"])

    def test_no_artifacts_dir_writes_only_state_index(self):
        aid = self.spawn("worker", "--interactive")
        meta = self.meta(aid)
        meta["artifacts_dir"] = None
        (self.agent_root / aid / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        self.assertEqual(self.done(aid, "done", self.write_file("w.md")).returncode, 0)
        self.assertTrue((self.agent_root / aid / "done.json").exists())
        self.assertTrue((self.state_dir / "done" / "sess-root" / f"{aid}.json").exists())
        self.assertFalse(list(self.root.glob(".agent-session/**/done")))

    def test_unwritable_durable_target_does_not_fail_done(self):
        aid = self.spawn("research", "--kind", "research")
        (self.state_dir / "done").write_text("not a dir", encoding="utf-8")
        r = self.done(aid, "done", self.write_file("r.md"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("not written", r.stderr)
        self.assertTrue((self.agent_root / aid / "done.json").exists())
        self.assertTrue((Path(self.meta(aid)["artifacts_dir"]) / "done" / f"{aid}.json").exists())

    def test_gc_artifacts_prunes_old_index_dirs(self):
        old, cur = self.state_dir / "done" / "sess-old", self.state_dir / "done" / "sess-root"
        for d in (old, cur):
            d.mkdir(parents=True)
            (d / "a.json").write_text("{}", encoding="utf-8")
            past = time.time() - 48 * 3600
            os.utime(d, (past, past))
        r = self.run_cli("gc", "--artifacts", "--dry-run", env=self.henv)
        self.assertIn(f"remove done records {old}", r.stdout)
        self.assertTrue(old.exists())
        r = self.run_cli("gc", "--artifacts", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(old.exists())
        self.assertTrue(cur.exists())


class HtmlReportTest(T1TestCase):
    def setUp(self):
        super().setUp()
        self.aid = self.spawn("research", "--kind", "research")
        self.dir = Path(self.meta(self.aid)["artifacts_dir"])
        self.report = self.dir / "research" / "topic.md"
        self.report.parent.mkdir(parents=True)
        self.report.write_text("# Topic\n\nfirst\n", encoding="utf-8")
        self.html = self.report.with_suffix(".html")

    def finish(self, env=None):
        r = self.done(self.aid, "done", str(self.report), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def wait_doc(self, *args, env=None):
        r = self.run_cli("wait", self.aid, "--close", *args, env=env or self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.json()

    def test_done_creates_page_and_wait_returns_it(self):
        self.assertIn(str(self.html), self.finish().stdout)
        self.assertIn("first", self.html.read_text(encoding="utf-8"))
        record = json.loads((self.agent_root / self.aid / "done.json").read_text(encoding="utf-8"))
        self.assertEqual(set(record), set(DONE_RECORD_KEYS))
        self.assertEqual(self.wait_doc(), {"status": "done", "result_file": str(self.report), "paths": {},
                                           "html_file": str(self.html)})

    def test_json_output_has_the_page_too(self):
        self.finish()
        doc = self.wait_doc("--json")
        self.assertEqual((doc["result_file"], doc["html_file"]), (str(self.report), str(self.html)))

    def test_done_refreshes_an_outdated_page(self):
        self.finish()
        self.report.write_text("# Topic\n\nsecond\n", encoding="utf-8")
        self.finish()
        self.assertIn("second", self.html.read_text(encoding="utf-8"))

    def test_outdated_page_is_not_returned(self):
        self.finish()
        self.report.write_text("# Topic\n\nchanged after done\n", encoding="utf-8")
        self.assertNotIn("html_file", self.wait_doc())

    def test_report_deleted_before_wait_keeps_the_result(self):
        self.finish()
        self.report.unlink()
        self.assertEqual(self.wait_doc(), {"status": "done", "result_file": str(self.report), "paths": {}})

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_done_succeeds_when_the_page_cannot_be_written(self):
        self.report.parent.chmod(0o555)
        self.addCleanup(self.report.parent.chmod, 0o755)
        self.assertNotIn(".html", self.finish().stdout)
        self.assertFalse(self.html.exists())
        self.assertNotIn("html_file", self.wait_doc())

    def done_with_patched_renderer(self, patch):
        code = ("import os, sys\n"
                f"sys.path.insert(0, {str(LIB)!r})\n"
                "from herdragent import cli\n"
                "from herdragent.render import twins\n"
                f"{patch}"
                "sys.exit(cli.main(sys.argv[1:]))\n")
        p = subprocess.run([sys.executable, "-c", code, "done", "--status", "done", "--result-file",
                            str(self.report)], env=self.agent_env(self.aid), capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def test_pages_are_created_before_the_result_is_recorded(self):
        p = self.done_with_patched_renderer(
            "def spy(*args, **kwargs):\n"
            "    record = os.path.join(os.environ['HERDR_AGENT_DIR'], 'done.json')\n"
            "    print('done.json exists:', os.path.exists(record), file=sys.stderr)\n"
            "    return []\n"
            "twins.render_missing = spy\n")
        self.assertIn("done.json exists: False", p.stderr)
        self.assertTrue((self.agent_root / self.aid / "done.json").exists())

    def test_rejected_plan_gets_no_page(self):
        aid = self.spawn("planner", "--kind", "planner")
        plan = Path(self.meta(aid)["artifacts_dir"]) / "plan.md"
        plan.write_text("# Not a plan\n", encoding="utf-8")
        r = self.done(aid, "approved", str(plan), f"plan={plan}")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("format", r.stderr)
        self.assertFalse(plan.with_suffix(".html").exists())

    def test_done_succeeds_when_rendering_raises(self):
        p = self.done_with_patched_renderer(
            "def broken(*args, **kwargs):\n"
            "    raise RuntimeError('renderer broke')\n"
            "twins.render_missing = twins.fresh_twin = broken\n")
        self.assertIn("renderer broke", p.stderr)
        self.assertEqual(self.wait_doc()["result_file"], str(self.report))

    def test_html_off(self):
        self.finish(dict(self.agent_env(self.aid), HERDR_AGENTS_HTML="off"))
        self.assertFalse(self.html.exists())
        self.finish()
        self.assertTrue(self.html.exists())
        self.assertNotIn("html_file", self.wait_doc(env=dict(self.henv, HERDR_AGENTS_HTML="off")))


class PlanApprovalMarkerTest(T1TestCase):
    def test_planner_approved_writes_marker(self):
        aid = self.spawn("planner", "--kind", "planner")
        plan = self.write_file("plan.md", VALID_PLAN)
        self.assertEqual(self.done(aid, "approved", plan, f"plan={plan}").returncode, 0)
        r = self.run_cli("wait", aid, "--close", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        marker = self.state_dir / "plan-approvals" / "sess-root.json"
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8"))["plan_path"], plan)
        self.assertIn(f"The plan was approved in the planner's tab: {plan}", r.stderr)
        self.assertIn("shift+tab", r.stderr)
        self.assertEqual(set(json.loads(r.stdout)), {"status", "result_file", "paths"})

    def test_rejected_writes_no_marker(self):
        aid = self.spawn("planner", "--kind", "planner")
        self.assertEqual(self.done(aid, "rejected", self.write_file("r.md")).returncode, 0)
        r = self.run_cli("wait", aid, "--close", env=self.henv)
        self.assertEqual(r.returncode, 0)
        self.assertFalse((self.state_dir / "plan-approvals").exists())
        self.assertNotIn("shift+tab", r.stderr)


class ArtifactsCommandTest(T1TestCase):
    def test_prints_and_creates(self):
        r = self.run_cli("artifacts", "--task", "Fix Bug", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        path = r.stdout.strip()
        self.assertEqual(path, os.path.join(str(self.root), ".agent-session", "sess-root", "fix-bug"))
        self.assertTrue(os.path.isdir(path))
        r = self.run_cli("artifacts", env=self.henv)
        self.assertEqual(r.stdout.strip(), os.path.join(str(self.root), ".agent-session", "sess-root"))
        r = self.run_cli("artifacts", env=self.herdr_env(HERDR_ARTIFACTS_DIR=path))
        self.assertEqual(r.stdout.strip(), path)

    def test_without_session(self):
        r = self.run_cli("artifacts", env=self.herdr_env())
        self.assertEqual(r.returncode, 2)

    def test_dir_survives_close(self):
        aid = self.spawn("research", "--kind", "research")
        d = self.meta(aid)["artifacts_dir"]
        self.assertEqual(self.run_cli("close", aid, "--force", env=self.henv).returncode, 0)
        self.assertTrue(os.path.isdir(d))


if __name__ == "__main__":
    unittest.main()
