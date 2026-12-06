import json
import os
import subprocess
import sys
import unittest
from unittest import mock

from _base import LIB, IsolatedTestCase

sys.path.insert(0, str(LIB))

from herdragent import artifacts, worktree  # noqa: E402

ROOT_SID = "root-sid-1"


def git(*args, cwd):
    subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                   check=True, capture_output=True, text=True)


class RepoCase(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "repo"
        (self.repo / "pkg" / "deep").mkdir(parents=True)
        (self.repo / "pkg" / "deep" / "f.txt").write_text("x", encoding="utf-8")
        (self.repo / ".gitignore").write_text("build/\n", encoding="utf-8")
        (self.repo / "build").mkdir()
        git("init", "-q", cwd=self.repo)
        git("add", ".", cwd=self.repo)
        git("commit", "-q", "-m", "init", cwd=self.repo)
        self.wt = self.repo / ".worktrees" / "task"
        git("worktree", "add", "-q", "-b", "task/task", str(self.wt), cwd=self.repo)
        (self.repo / ".git" / "info" / "exclude").write_text("/.worktrees/\n.agent-session/\n", encoding="utf-8")
        self.state_dir = self.root / "wt-state"
        self.env = {**os.environ, "AGENT_WORKTREE_STATE_DIR": str(self.state_dir)}

    def write_state(self, sid=ROOT_SID, status="active", repos=None, raw=None):
        path = self.state_dir / "sessions" / f"{sid}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        if raw is not None:
            path.write_text(raw, encoding="utf-8")
            return
        if repos is None:
            repos = [{"main_root": str(self.repo), "worktree": str(self.wt), "branch": "task/task",
                      "base_sha": "x", "links": [], "copied": [], "deps_isolated": False, "created_at": "now"}]
        path.write_text(json.dumps({"version": 1, "root_session_id": sid, "status": status, "mode": "single",
                                    "anchor": str(self.repo), "task": {"slug": "task"}, "repos": repos,
                                    "future_field": 1}), encoding="utf-8")

    def redirect(self, path, sid=ROOT_SID):
        return worktree.redirect(str(path), sid, env=self.env)


class MainRootTest(RepoCase):
    def test_main_root_from_main_and_linked_worktree(self):
        self.assertEqual(worktree.main_root_of(str(self.repo / "pkg")), str(self.repo))
        self.assertEqual(worktree.main_root_of(str(self.wt)), str(self.repo))
        self.assertEqual(worktree.main_root_of(str(self.wt / "pkg" / "deep")), str(self.repo))

    def failing_worktree_list(self):
        real = worktree._git

        def fake(path, *args):
            if args[:1] == ("worktree",):
                return subprocess.CompletedProcess(["git"], 1, "", "boom")
            return real(path, *args)

        return mock.patch.object(worktree, "_git", fake)

    def test_fallback_when_worktree_list_fails_uses_dirname_of_dot_git_common_dir(self):
        with self.failing_worktree_list():
            self.assertEqual(worktree.main_root_of(str(self.wt / "pkg")), str(self.repo))

    def test_fallback_when_worktree_list_is_empty_uses_dirname_of_dot_git_common_dir(self):
        with mock.patch.object(worktree, "_first_worktree", return_value=None):
            self.assertEqual(worktree.main_root_of(str(self.wt)), str(self.repo))

    def test_fallback_without_dot_git_common_dir_is_the_toplevel(self):
        bare = self.root / "store.git"
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True)
        git("worktree", "add", "-q", "--orphan", "-b", "main", str(self.root / "bare-wt"), cwd=bare)
        wt = self.root / "bare-wt"
        self.assertEqual(worktree.main_root_of(str(wt)), str(wt))
        with self.failing_worktree_list():
            self.assertEqual(worktree.main_root_of(str(wt)), str(wt))
        with mock.patch.object(worktree, "_first_worktree", return_value=None):
            self.assertEqual(worktree.main_root_of(str(wt)), str(wt))

    def test_outside_git_is_none(self):
        plain = self.root / "plain"
        plain.mkdir()
        self.assertIsNone(worktree.main_root_of(str(plain)))

    def test_alias_path_is_realpath(self):
        link = self.root / "alias"
        link.symlink_to(self.repo)
        self.assertEqual(worktree.main_root_of(str(link / "pkg")), str(self.repo))


class BaseDirTest(RepoCase):
    def test_linked_worktree_base_dir_is_main_checkout(self):
        for p in (self.wt, self.wt / "pkg" / "deep"):
            with self.subTest(path=str(p)):
                self.assertEqual(artifacts.base_dir(p), self.repo)

    def test_main_checkout_and_subdir(self):
        self.assertEqual(artifacts.base_dir(self.repo), self.repo)
        self.assertEqual(artifacts.base_dir(self.repo / "pkg"), self.repo)

    def test_outside_git_uses_realpath(self):
        plain = self.root / "plain"
        plain.mkdir()
        self.assertEqual(artifacts.base_dir(plain), plain)

    def test_root_dir_in_worktree_points_to_main(self):
        self.assertEqual(artifacts.root_dir(self.wt / "pkg", "s1"), self.repo / ".agent-session" / "s1")


class RedirectTest(RepoCase):
    def test_main_checkout_paths_map_into_worktree(self):
        self.write_state()
        self.assertEqual(self.redirect(self.repo), str(self.wt))
        self.assertEqual(self.redirect(self.repo / "pkg"), str(self.wt / "pkg"))
        self.assertEqual(self.redirect(self.repo / "pkg" / "deep"), str(self.wt / "pkg" / "deep"))

    def test_subdirectory_missing_in_worktree_falls_back_to_worktree_root(self):
        (self.repo / "untracked-dir").mkdir()
        self.write_state()
        self.assertEqual(self.redirect(self.repo / "untracked-dir"), str(self.wt))

    def test_alias_of_main_checkout_is_redirected(self):
        link = self.root / "alias"
        link.symlink_to(self.repo)
        self.write_state()
        self.assertEqual(self.redirect(link / "pkg"), str(self.wt / "pkg"))

    def test_unchanged_cases(self):
        self.write_state()
        plain = self.root / "plain"
        plain.mkdir()
        (self.repo / ".agent-session" / "s").mkdir(parents=True)
        cases = {
            "worktree": self.wt,
            "worktree subdir": self.wt / "pkg",
            "inside .worktrees": self.repo / ".worktrees" / "other",
            "outside repo": plain,
            "agent-session": self.repo / ".agent-session" / "s",
            "ignored": self.repo / "build",
            "git dir": self.repo / ".git" / "info",
        }
        for name, path in cases.items():
            if not path.exists():
                path.mkdir(parents=True)
            with self.subTest(name):
                self.assertEqual(self.redirect(path), str(path))

    def test_other_root_session_is_unchanged(self):
        self.write_state()
        self.assertEqual(self.redirect(self.repo, "other-sid"), str(self.repo))
        self.assertEqual(self.redirect(self.repo, ""), str(self.repo))

    def test_missing_corrupt_or_finished_state_is_unchanged(self):
        self.assertEqual(self.redirect(self.repo), str(self.repo))
        for raw in ("{not json", "[]", '{"status": "active"}', '{"status": "active", "repos": "x"}'):
            with self.subTest(raw=raw):
                self.write_state(raw=raw)
                self.assertEqual(self.redirect(self.repo), str(self.repo))
        self.write_state(status="finished")
        self.assertEqual(self.redirect(self.repo), str(self.repo))

    def test_unsafe_session_id_is_unchanged(self):
        self.write_state()
        for sid in ("../" + ROOT_SID, "a/b", ".hidden"):
            with self.subTest(sid=sid):
                self.assertEqual(self.redirect(self.repo, sid), str(self.repo))

    def test_lazy_repo_without_worktree_is_unchanged(self):
        other = self.root / "other"
        other.mkdir()
        git("init", "-q", cwd=other)
        self.write_state(repos=[
            {"main_root": str(self.repo), "worktree": str(self.wt)},
            {"main_root": str(other), "worktree": ""},
            {"main_root": str(other)},
            "junk",
        ])
        self.assertEqual(self.redirect(other), str(other))
        self.assertEqual(self.redirect(self.repo), str(self.wt))

    def test_missing_worktree_directory_is_unchanged(self):
        self.write_state(repos=[{"main_root": str(self.repo), "worktree": str(self.root / "gone")}])
        self.assertEqual(self.redirect(self.repo), str(self.repo))

    def test_nested_repo_inside_main_checkout_is_unchanged(self):
        nested = self.repo / "vendor" / "inner"
        (nested / "sub").mkdir(parents=True)
        git("init", "-q", cwd=nested)
        self.write_state()
        self.assertEqual(self.redirect(nested), str(nested))
        self.assertEqual(self.redirect(nested / "sub"), str(nested / "sub"))
        self.assertEqual(self.redirect(self.repo / "vendor"), str(self.wt))

    def test_submodule_inside_main_checkout_is_unchanged(self):
        origin = self.root / "origin"
        origin.mkdir()
        (origin / "f.txt").write_text("y", encoding="utf-8")
        git("init", "-q", cwd=origin)
        git("add", ".", cwd=origin)
        git("commit", "-q", "-m", "init", cwd=origin)
        git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(origin), "libs/sub", cwd=self.repo)
        self.write_state()
        sub = self.repo / "libs" / "sub"
        self.assertEqual(worktree.main_root_of(str(sub)), str(sub.resolve()))
        self.assertEqual(self.redirect(sub), str(sub))

    def test_separate_git_dir_repo_main_root_is_toplevel(self):
        other = self.root / "sep"
        other.mkdir()
        git("init", "-q", "--separate-git-dir", str(self.root / "sep-gitdir"), cwd=other)
        self.assertEqual(worktree.main_root_of(str(other)), str(other.resolve()))

    def test_state_entry_for_nested_repo_redirects_within_it(self):
        nested = self.repo / "vendor" / "inner"
        nested.mkdir(parents=True)
        git("init", "-q", cwd=nested)
        (nested / "f").write_text("x", encoding="utf-8")
        git("add", ".", cwd=nested)
        git("commit", "-q", "-m", "i", cwd=nested)
        nwt = self.root / "inner-wt"
        git("worktree", "add", "-q", "-b", "t", str(nwt), cwd=nested)
        self.write_state(repos=[
            {"main_root": str(self.repo), "worktree": str(self.wt)},
            {"main_root": str(nested), "worktree": str(nwt)},
        ])
        self.assertEqual(self.redirect(nested), str(nwt))

    def test_repo_under_agent_session_ancestor_is_redirected(self):
        proj = self.root / ".agent-session" / "t" / "proj"
        (proj / "src").mkdir(parents=True)
        (proj / "src" / "f.txt").write_text("x", encoding="utf-8")
        git("init", "-q", cwd=proj)
        git("add", ".", cwd=proj)
        git("commit", "-q", "-m", "init", cwd=proj)
        pwt = self.root / "proj-wt"
        git("worktree", "add", "-q", "-b", "t", str(pwt), cwd=proj)
        (proj / ".agent-session" / "x").mkdir(parents=True)
        self.write_state(repos=[{"main_root": str(proj), "worktree": str(pwt)}])
        self.assertEqual(self.redirect(proj / "src"), str(pwt / "src"))
        self.assertEqual(self.redirect(proj / ".agent-session" / "x"), str(proj / ".agent-session" / "x"))

    def test_nonexistent_cwd_maps_to_worktree_fallback(self):
        self.write_state()
        self.assertEqual(self.redirect(self.repo / "no" / "such"), str(self.wt))

    def test_main_root_of_nonexistent_path_uses_nearest_existing_dir(self):
        self.assertEqual(worktree.main_root_of(str(self.repo / "no" / "such")), str(self.repo))

    def test_state_dir_resolution(self):
        env = {"XDG_STATE_HOME": str(self.root / "xdg")}
        self.assertEqual(worktree.state_dir(env), str(self.root / "xdg" / "agent-worktree"))
        env["AGENT_WORKTREE_STATE_DIR"] = str(self.root / "explicit")
        self.assertEqual(worktree.state_dir(env), str(self.root / "explicit"))


TRUST_PROBE = """
import json, os, sys
sys.path.insert(0, os.environ["PROBE_LIB"])
from herdragent import cli, spawn
seen = []
real = spawn.ensure_trusted
spawn.ensure_trusted = lambda cwd: (seen.append(cwd), real(cwd))[1]
try:
    rc = cli.main(sys.argv[1:])
finally:
    with open(os.environ["PROBE_OUT"], "w", encoding="utf-8") as f:
        json.dump(seen, f)
sys.exit(rc or 0)
"""


class SpawnRedirectTest(RepoCase):
    def setUp(self):
        super().setUp()
        self.henv = self.herdr_env(AGENT_WORKTREE_STATE_DIR=str(self.state_dir), HERDR_ROOT_SESSION_ID=ROOT_SID)

    def spawn(self, cwd, *extra, env=None):
        r = self.run_cli("spawn", "worker", "--prompt", "x", "--cwd", str(cwd), *extra, env=env or self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        aid = r.stdout.strip()
        meta = json.loads((self.agent_root / aid / "meta.json").read_text(encoding="utf-8"))
        create = next(c for c in self.fake_calls() if c[:2] == ["tab", "create"])
        return meta, create

    def test_tab_starts_in_worktree(self):
        self.write_state()
        meta, create = self.spawn(self.repo / "pkg")
        self.assertEqual(create[create.index("--cwd") + 1], str(self.wt / "pkg"))
        self.assertEqual(meta["cwd"], str(self.wt / "pkg"))
        self.assertEqual(meta["cwd_redirected_from"], str(self.repo / "pkg"))

    def test_ensure_trusted_receives_the_redirected_cwd(self):
        self.write_state()
        out = self.root / "trust-seen.json"
        env = {**self.henv, "PROBE_LIB": str(LIB), "PROBE_OUT": str(out)}
        p = subprocess.run([sys.executable, "-c", TRUST_PROBE, "spawn", "worker", "--prompt", "x", "--cwd",
                    str(self.repo / "pkg")], env=env, capture_output=True, text=True, cwd=str(self.root))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8")), [str(self.wt / "pkg")])

    def test_no_state_keeps_cwd(self):
        meta, create = self.spawn(self.repo / "pkg")
        self.assertEqual(create[create.index("--cwd") + 1], str(self.repo / "pkg"))
        self.assertNotIn("cwd_redirected_from", meta)

    def test_other_root_session_keeps_cwd(self):
        self.write_state(sid="someone-else")
        meta, create = self.spawn(self.repo)
        self.assertEqual(create[create.index("--cwd") + 1], str(self.repo))
        self.assertNotIn("cwd_redirected_from", meta)

    def test_session_id_falls_back_to_claude_code_session(self):
        self.write_state()
        env = self.herdr_env(AGENT_WORKTREE_STATE_DIR=str(self.state_dir), CLAUDE_CODE_SESSION_ID=ROOT_SID)
        meta, create = self.spawn(self.repo, env=env)
        self.assertEqual(create[create.index("--cwd") + 1], str(self.wt))

    def test_artifacts_stay_in_main_checkout(self):
        self.write_state()
        meta, create = self.spawn(self.repo, "--task", "my-task")
        art = meta["artifacts_dir"]
        self.assertEqual(art, str(self.repo / ".agent-session" / ROOT_SID / "my-task"))
        self.assertTrue(os.path.isdir(art))
        self.assertFalse((self.wt / ".agent-session").exists())

    def test_list_json_exposes_cwd_and_root_session(self):
        self.write_state()
        meta, _ = self.spawn(self.repo / "pkg")
        corrupt = self.agent_root / "broken-1"
        corrupt.mkdir()
        (corrupt / "meta.json").write_text("{", encoding="utf-8")
        r = self.run_cli("list", "--json", env=self.henv)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = {row["id"]: row for row in r.json()}
        row = rows[meta["id"]]
        self.assertEqual(row["cwd"], str(self.wt / "pkg"))
        self.assertEqual(row["root_session_id"], ROOT_SID)
        for key in ("id", "status", "live", "tab", "age_min"):
            self.assertIn(key, row)
        self.assertEqual(rows["broken-1"]["cwd"], None)
        self.assertEqual(rows["broken-1"]["root_session_id"], None)


if __name__ == "__main__":
    unittest.main()
