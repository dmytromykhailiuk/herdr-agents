import fcntl
import json
import subprocess
import sys
import time
from contextlib import contextmanager

from _base import CLI, IsolatedTestCase, Result

VALID_PLAN = """# Plan

## Context
Why.

## Decisions
| # | Decision | Why |
|---|---|---|

## Tasks

### T1 Do it
- **Repo:** /repo
- **Files:** a.py
- **Depends on:** —
- **Model/effort:** sonnet medium
- **Steps:**
  1. edit
- **Acceptance:**
  - works

## Verification
Run tests.

## Risks
- none
"""


class T1TestCase(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.fake_add_pane("w1:p1", "w1:t1")
        self.henv = self.herdr_env(CLAUDE_CODE_SESSION_ID="sess-root")

    @contextmanager
    def fake_locked(self):
        with open(str(self.fake_state) + ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                state = self.fake_read()
                yield state
                self.fake_write(state)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def meta(self, aid):
        return json.loads((self.agent_root / aid / "meta.json").read_text(encoding="utf-8"))

    def spawn(self, *args, env=None, prompt="hello"):
        r = self.run_cli("spawn", *args, "--prompt", prompt, env=env or self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def agent_env(self, aid):
        m = self.meta(aid)
        pane = self.fake_panes()[m["pane_id"]]
        env = self.herdr_env(**pane["env"])
        env.update(HERDR_PANE_ID=m["pane_id"], HERDR_TAB_ID=m["tab_id"], CLAUDE_CODE_SESSION_ID=m["session_id"])
        return env

    def set_status(self, aid, status):
        pane_id = self.meta(aid)["pane_id"]
        with self.fake_locked() as state:
            state["panes"][pane_id]["agent_status"] = status

    def kill_tab(self, aid):
        tab = self.meta(aid)["tab_id"]
        with self.fake_locked() as state:
            for pid in [p for p, v in state["panes"].items() if v["tab_id"] == tab]:
                del state["panes"][pid]
            state["tabs"].pop(tab, None)

    def write_file(self, name, text="result\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return str(path)

    def done(self, aid, status, result_file, *paths, env=None):
        args = ["done", "--status", status, "--result-file", result_file]
        for p in paths:
            args += ["--path", p]
        return self.run_cli(*args, env=env or self.agent_env(aid))

    def popen_cli(self, *args, env=None):
        return subprocess.Popen([sys.executable, str(CLI), *args], env=env or self.henv, cwd=str(self.root),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def wait_for_agent(self, prefix, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.agent_root.exists():
                for d in self.agent_root.iterdir():
                    m = d / "meta.json"
                    if d.name.startswith(prefix) and m.exists():
                        try:
                            meta = json.loads(m.read_text(encoding="utf-8"))
                        except ValueError:
                            continue
                        if meta.get("status") == "working":
                            return d.name
            time.sleep(0.2)
        self.fail(f"no working agent {prefix}* after {timeout}s")

    def communicate(self, proc, timeout=60):
        out, err = proc.communicate(timeout=timeout)
        proc.stdout, proc.stderr = out, err
        return Result(proc)

    def tab_exists(self, tab_id):
        return tab_id in self.fake_tabs()

    def env_of(self, aid):
        return self.fake_panes()[self.meta(aid)["pane_id"]]["env"]
