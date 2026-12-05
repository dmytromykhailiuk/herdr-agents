import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import LIB  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent.review import diff  # noqa: E402


class RepoMixin:
    def setUp(self):
        super().setUp()
        self.base_dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="herdr-review-test-")))
        self.addCleanup(shutil.rmtree, self.base_dir, True)
        gitconfig = self.base_dir / "gitconfig"
        gitconfig.write_text("", encoding="utf-8")
        patcher = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(gitconfig), "GIT_CONFIG_NOSYSTEM": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, repo, *args, check=True):
        proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, timeout=30)
        if check and proc.returncode != 0:
            raise AssertionError(f"git {args} failed: {proc.stderr}")
        return proc.stdout

    def make_repo(self, name="repo", branch="main", files=None):
        repo = self.base_dir / name
        repo.mkdir(parents=True)
        self.git(repo, "init", "-q", "-b", branch)
        self.git(repo, "config", "user.name", "Test")
        self.git(repo, "config", "user.email", "test@example.com")
        self.git(repo, "config", "commit.gpgsign", "false")
        for rel, content in (files or {"a.py": "a\nb\nc\n"}).items():
            self.write(repo, rel, content)
        self.commit(repo, "init")
        return repo

    def write(self, repo, rel, content):
        path = Path(repo) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    def commit(self, repo, msg="c"):
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-q", "-m", msg)
        return self.git(repo, "rev-parse", "HEAD").strip()

    def by_path(self, review):
        return {f.path: f for f in review.files}


class BaseTest(RepoMixin, unittest.TestCase):
    def test_merge_base_with_local_main(self):
        repo = self.make_repo()
        a = self.git(repo, "rev-parse", "HEAD").strip()
        self.git(repo, "checkout", "-q", "-b", "feat")
        self.write(repo, "a.py", "a\nB\nc\n")
        self.commit(repo, "feat")
        self.write(repo, "b.py", "new\n")
        review = diff.collect([str(repo)])
        r = review.repos[0]
        self.assertEqual((r["base_ref"], r["base_sha"], r["head_ref"]), ("main", a, "feat"))
        self.assertEqual(r["path"], str(repo))
        self.assertEqual(sorted(self.by_path(review)), ["a.py", "b.py"])

    def test_origin_head_preferred(self):
        repo = self.make_repo(branch="trunk")
        a = self.git(repo, "rev-parse", "HEAD").strip()
        self.git(repo, "update-ref", "refs/remotes/origin/trunk", a)
        self.git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        self.write(repo, "a.py", "changed\n")
        self.commit(repo, "local")
        r = diff.collect([str(repo)]).repos[0]
        self.assertEqual((r["base_ref"], r["base_sha"]), ("origin/trunk", a))

    def test_merge_base_equal_to_head_uses_head(self):
        repo = self.make_repo()
        head = self.git(repo, "rev-parse", "HEAD").strip()
        self.write(repo, "a.py", "x\n")
        r = diff.collect([str(repo)]).repos[0]
        self.assertEqual((r["base_ref"], r["base_sha"], r["head_ref"]), ("HEAD", head, "main"))

    def test_explicit_base(self):
        repo = self.make_repo()
        a = self.git(repo, "rev-parse", "HEAD").strip()
        self.write(repo, "a.py", "1\n")
        self.commit(repo)
        review = diff.collect([str(repo)], base=a)
        self.assertEqual(review.repos[0]["base_sha"], a)
        self.assertEqual(review.repos[0]["base_ref"], a)
        self.assertEqual([f.path for f in review.files], ["a.py"])

    def test_unknown_base_and_non_repo_raise(self):
        repo = self.make_repo()
        with self.assertRaises(diff.GitError):
            diff.collect([str(repo)], base="no-such-ref")
        plain = self.base_dir / "plain"
        plain.mkdir()
        with self.assertRaises(diff.GitError):
            diff.collect([str(plain)])
        with self.assertRaises(diff.GitError):
            diff.collect([str(self.base_dir / "missing")])

    def test_empty_diff(self):
        repo = self.make_repo()
        self.assertEqual(diff.collect([str(repo)]).files, [])

    def test_two_repos_and_duplicates(self):
        r1 = self.make_repo("x/repo")
        r2 = self.make_repo("y/repo")
        self.write(r1, "a.py", "1\n")
        self.write(r2, "a.py", "2\n")
        review = diff.collect([str(r1), str(r2), str(r1 / ".")])
        self.assertEqual([r["name"] for r in review.repos], ["repo", "repo-2"])
        self.assertEqual(len(review.files), 2)
        self.assertNotEqual(review.files[0].id, review.files[1].id)


class FileKindsTest(RepoMixin, unittest.TestCase):
    def index_state(self, repo):
        status = self.git(repo, "status", "--porcelain")
        cached = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=repo).returncode
        data = (Path(repo) / ".git" / "index").read_bytes()
        return status, cached, hashlib.sha256(data).hexdigest()

    def test_untracked_does_not_touch_index(self):
        repo = self.make_repo()
        self.write(repo, "a.py", "a\nB\nc\n")
        self.write(repo, "dir/new.py", "x\ny\n")
        self.write(repo, "ignored.log", "x\n")
        self.write(repo, ".gitignore", "*.log\n")
        before = self.index_state(repo)
        review = diff.collect([str(repo)])
        self.assertEqual(self.index_state(repo), before)
        files = self.by_path(review)
        self.assertNotIn("ignored.log", files)
        new = files["dir/new.py"]
        self.assertEqual((new.status, new.old_path, new.additions, new.deletions), ("added", None, 2, 0))
        self.assertTrue(new.untracked)
        hunk = new.api()["hunks"][0]
        self.assertEqual((hunk["old_start"], hunk["old_lines"], hunk["new_start"], hunk["new_lines"]), (0, 0, 1, 2))
        self.assertEqual([(ln["type"], ln["old"], ln["new"], ln["text"]) for ln in hunk["lines"]],
                         [("add", None, 1, "x"), ("add", None, 2, "y")])

    def test_modified_hunk_lines(self):
        repo = self.make_repo(files={"a.py": "".join(f"{i}\n" for i in range(1, 11))})
        self.write(repo, "a.py", "".join(f"{i}\n" for i in range(1, 11)).replace("5\n", "five\n"))
        f = diff.collect([str(repo)]).files[0]
        api = f.api()
        self.assertEqual((api["status"], api["old_path"], api["additions"], api["deletions"], api["language"]),
                         ("modified", "a.py", 1, 1, "python"))
        h = api["hunks"][0]
        self.assertEqual(h["header"], "@@ -2,7 +2,7 @@")
        rows = [(ln["type"], ln["old"], ln["new"], ln["text"]) for ln in h["lines"]]
        self.assertEqual(rows[2], ("context", 4, 4, "4"))
        self.assertEqual(rows[3], ("del", 5, None, "5"))
        self.assertEqual(rows[4], ("add", None, 5, "five"))
        self.assertEqual(rows[5], ("context", 6, 6, "6"))

    def test_staged_change_included(self):
        repo = self.make_repo()
        self.write(repo, "staged.py", "s\n")
        self.git(repo, "add", "staged.py")
        f = self.by_path(diff.collect([str(repo)]))["staged.py"]
        self.assertEqual((f.status, f.untracked), ("added", False))

    def test_rename_and_delete(self):
        repo = self.make_repo(files={"old.py": "".join(f"line {i}\n" for i in range(20)), "gone.py": "g\n"})
        self.git(repo, "mv", "old.py", "new.py")
        self.write(repo, "new.py", "".join(f"line {i}\n" for i in range(20)) + "extra\n")
        (repo / "gone.py").unlink()
        files = self.by_path(diff.collect([str(repo)]))
        ren = files["new.py"]
        self.assertEqual((ren.status, ren.old_path, ren.additions, ren.deletions), ("renamed", "old.py", 1, 0))
        gone = files["gone.py"]
        self.assertEqual((gone.status, gone.old_path, gone.deletions), ("deleted", "gone.py", 1))

    def test_binary_tracked_and_untracked(self):
        repo = self.make_repo(files={"img.bin": b"\x00\x01\x02"})
        self.write(repo, "img.bin", b"\x00\x01\x03\x04")
        self.write(repo, "blob.dat", b"abc\x00def")
        files = self.by_path(diff.collect([str(repo)]))
        for path in ("img.bin", "blob.dat"):
            api = files[path].api()
            self.assertEqual((api["status"], api["hunks"]), ("binary", []), path)

    def test_too_large_tracked_and_untracked(self):
        repo = self.make_repo()
        self.write(repo, "big.txt", "".join(f"{i}\n" for i in range(3001)))
        self.git(repo, "add", "big.txt")
        self.write(repo, "huge.txt", ("x" * 99 + "\n") * 11000)
        self.write(repo, "ok.txt", "".join(f"{i}\n" for i in range(3000)))
        files = self.by_path(diff.collect([str(repo)]))
        big = files["big.txt"]
        self.assertTrue(big.too_large)
        self.assertEqual(big.api()["hunks"], [])
        self.assertEqual(big.additions, 3001)
        self.assertEqual(len(big.hunks()[0]["lines"]), 3001)
        huge = files["huge.txt"]
        self.assertTrue(huge.too_large)
        self.assertEqual(huge.additions, 11000)
        self.assertEqual(huge.api()["hunks"], [])
        self.assertEqual(len(huge.hunks()[0]["lines"]), 11000)
        self.assertFalse(files["ok.txt"].too_large)

    def test_noprefix_and_user_diff_config(self):
        repo = self.make_repo(files={"src/a.py": "a\nb\n"})
        for key, value in (("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true"), ("color.ui", "always"),
                           ("diff.renames", "false"), ("core.quotePath", "true")):
            self.git(repo, "config", key, value)
        self.write(repo, "src/a.py", "a\nc\n")
        self.git(repo, "mv", "src/a.py", "src/b.py")
        self.write(repo, "src/ü.py", "u\n")
        self.git(repo, "add", "src/ü.py")
        files = self.by_path(diff.collect([str(repo)]))
        self.assertEqual(sorted(files), ["src/b.py", "src/ü.py"])
        self.assertEqual((files["src/b.py"].status, files["src/b.py"].old_path), ("renamed", "src/a.py"))
        texts = [ln["text"] for h in files["src/b.py"].hunks() for ln in h["lines"]]
        self.assertIn("c", texts)
        self.assertFalse(any("\x1b[" in t for t in texts))

    def test_unicode_spaces_and_quotes(self):
        repo = self.make_repo(files={"dir with space/файл.txt": "1\n", 'q"uote\tx.txt': "1\n", "a.py": "a\n"})
        self.write(repo, "dir with space/файл.txt", "2\n")
        self.write(repo, 'q"uote\tx.txt', "2\n")
        self.write(repo, "нова папка/a b.py", "n\n")
        files = self.by_path(diff.collect([str(repo)]))
        self.assertEqual(sorted(files), sorted(["dir with space/файл.txt", "нова папка/a b.py", 'q"uote\tx.txt']))
        for f in files.values():
            self.assertTrue(f.hunks(), f.path)
        self.assertEqual(files["dir with space/файл.txt"].old_path, "dir with space/файл.txt")

    def test_no_newline_at_end_is_meta(self):
        repo = self.make_repo(files={"a.txt": "a\nb\n"})
        self.write(repo, "a.txt", "a\nc")
        self.write(repo, "u.txt", "only")
        files = self.by_path(diff.collect([str(repo)]))
        lines = files["a.txt"].hunks()[0]["lines"]
        self.assertEqual(lines[-1], {"type": "meta", "old": None, "new": None,
                                     "text": "\\ No newline at end of file"})
        self.assertEqual(files["a.txt"].additions, 1)
        ulines = files["u.txt"].hunks()[0]["lines"]
        self.assertEqual([ln["type"] for ln in ulines], ["add", "meta"])

    def test_symlink_untracked(self):
        repo = self.make_repo()
        os.symlink("/etc/hosts", repo / "link")
        f = self.by_path(diff.collect([str(repo)]))["link"]
        self.assertTrue(f.symlink_new)
        self.assertEqual([ln["text"] for ln in f.hunks()[0]["lines"] if ln["type"] == "add"], ["/etc/hosts"])
        self.assertEqual(diff.split_lines(diff.side_text(f, "new")), ["/etc/hosts"])

    def test_side_text(self):
        repo = self.make_repo(files={"a.py": "a\nb\n"})
        self.write(repo, "a.py", "a\nB\nc\n")
        f = diff.collect([str(repo)]).files[0]
        self.assertEqual(diff.split_lines(diff.side_text(f, "old")), ["a", "b"])
        self.assertEqual(diff.split_lines(diff.side_text(f, "new")), ["a", "B", "c"])

    def test_ids_stable_and_languages(self):
        repo = self.make_repo()
        self.write(repo, "a.py", "z\n")
        self.write(repo, "Dockerfile", "FROM x\n")
        ids1 = {f.path: f.id for f in diff.collect([str(repo)]).files}
        ids2 = {f.path: f.id for f in diff.collect([str(repo)]).files}
        self.assertEqual(ids1, ids2)
        self.assertEqual(len(set(ids1.values())), 2)
        self.assertEqual(diff.language("x/y.ts"), "typescript")
        self.assertEqual(diff.language("Dockerfile"), "dockerfile")
        self.assertEqual(diff.language("Makefile"), "makefile")
        self.assertEqual(diff.language("README"), "plaintext")
        self.assertEqual(diff.language("a.unknownext"), "plaintext")


class ParseTest(unittest.TestCase):
    def test_unquote_c(self):
        self.assertEqual(diff.unquote_c('"a\\tb\\"c\\\\d\\303\\274"'), ('a\tb"c\\dü', ""))

    def test_mode_only_and_binary_headers(self):
        patch = ("diff --git a/x y.sh b/x y.sh\nold mode 100644\nnew mode 100755\n"
                 "diff --git a/b.bin b/b.bin\nindex 1..2 100644\nBinary files a/b.bin and b/b.bin differ\n")
        entries = diff.parse_patch(patch)
        self.assertEqual([(e["old"], e["new"], e["binary"]) for e in entries],
                         [("x y.sh", "x y.sh", False), ("b.bin", "b.bin", True)])

    def test_suppressed_blank_context_line(self):
        patch = "diff --git a/a b/a\n--- a/a\n+++ b/a\n@@ -1,3 +1,3 @@\n x\n\n-y\n+z\n"
        lines = diff.parse_patch(patch)[0]["hunks"][0]["lines"]
        self.assertEqual([(ln["type"], ln["old"], ln["new"]) for ln in lines],
                         [("context", 1, 1), ("context", 2, 2), ("del", 3, None), ("add", None, 3)])


if __name__ == "__main__":
    unittest.main()
