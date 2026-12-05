import json
import os
import stat
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _base import LIB  # noqa: E402
from test_review_diff import RepoMixin  # noqa: E402

sys.path.insert(0, str(LIB))

from herdragent.review import diff, store  # noqa: E402


def comment(file_id, cid="c1", side="new", line=2, start_line=None, body="please fix"):
    return {"id": cid, "file_id": file_id, "side": side, "line": line, "start_line": start_line, "body": body}


def draft(*comments, verdict=None, score=None, body="", viewed=()):
    return {"verdict": verdict, "score": score, "body": body, "comments": list(comments), "viewed": list(viewed)}


class ValidateDraftTest(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(store.validate_draft(store.empty_draft()), [])
        d = draft(comment("f1"), comment("f1", "c2", side="old", line=5, start_line=3),
                  comment("f1", "c3", side="file", line=None), verdict="approve", score=5, viewed=["f1"])
        self.assertEqual(store.validate_draft(d), [])

    def test_invalid_values(self):
        cases = [
            draft(verdict="lgtm"),
            draft(score=6),
            draft(score=True),
            draft(score="3"),
            draft(comment("f1", side="middle")),
            draft(comment("f1", side="file", line=3)),
            draft(comment("f1", side="new", line=None)),
            draft(comment("f1", line=2, start_line=5)),
            draft(comment("f1", line=0)),
            draft(comment("", line=1)),
            draft(comment("f1"), comment("f1")),
            dict(draft(), viewed="f1"),
            dict(draft(), body=3),
            "not an object",
        ]
        for d in cases:
            with self.subTest(d=d):
                self.assertTrue(store.validate_draft(d))

    def test_submit_rules(self):
        empty = store.empty_draft()
        with_comment = draft(comment("f1"))
        self.assertTrue(store.validate_submit({"score": 3}, empty))
        self.assertTrue(store.validate_submit({"verdict": "approve"}, empty))
        self.assertTrue(store.validate_submit({"verdict": "approve", "score": 0}, empty))
        self.assertEqual(store.validate_submit({"verdict": "approve", "score": 4, "body": ""}, empty), [])
        for verdict in ("comment", "request_changes"):
            self.assertTrue(store.validate_submit({"verdict": verdict, "score": 3, "body": "  "}, empty))
            self.assertEqual(store.validate_submit({"verdict": verdict, "score": 3, "body": "why"}, empty), [])
            self.assertEqual(store.validate_submit({"verdict": verdict, "score": 3, "body": ""}, with_comment), [])


class ExcerptTest(unittest.TestCase):
    HUNKS = [{"header": "@@ -1,8 +1,8 @@", "old_start": 1, "old_lines": 8, "new_start": 1, "new_lines": 8,
              "lines": [{"type": "context", "old": i, "new": i, "text": f"l{i}"} for i in range(1, 5)]
              + [{"type": "del", "old": 5, "new": None, "text": "old5"},
                 {"type": "add", "old": None, "new": 5, "text": "new5"}]
              + [{"type": "context", "old": i, "new": i, "text": f"l{i}"} for i in range(6, 9)]},
             {"header": "@@ -20,2 +20,3 @@", "old_start": 20, "old_lines": 2, "new_start": 20, "new_lines": 3,
              "lines": [{"type": "context", "old": 20, "new": 20, "text": "l20"},
                        {"type": "add", "old": None, "new": 21, "text": "ins"},
                        {"type": "context", "old": 21, "new": 22, "text": "l21"}]}]

    def rows(self, ex):
        return [(e["type"], e["old"], e["new"], e["text"]) for e in ex]

    def test_new_side_range_with_context(self):
        ex = store.build_excerpt(self.HUNKS, comment("f", line=6, start_line=5))
        self.assertEqual(self.rows(ex), [("context", 2, 2, "l2"), ("context", 3, 3, "l3"), ("context", 4, 4, "l4"),
                                         ("del", 5, None, "old5"), ("add", None, 5, "new5"),
                                         ("context", 6, 6, "l6")])

    def test_old_side_single_line(self):
        ex = store.build_excerpt(self.HUNKS, comment("f", side="old", line=5))
        self.assertEqual(self.rows(ex)[-1], ("del", 5, None, "old5"))
        self.assertEqual(len(ex), 4)

    def test_outside_hunks_uses_file_lines(self):
        text = [f"l{i}" for i in range(1, 31)]
        ex = store.build_excerpt(self.HUNKS, comment("f", line=26), read_lines=lambda side: text)
        self.assertEqual(self.rows(ex), [("context", 22, 23, "l23"), ("context", 23, 24, "l24"),
                                         ("context", 24, 25, "l25"), ("context", 25, 26, "l26")])
        self.assertEqual(store.build_excerpt(self.HUNKS, comment("f", line=26)), [])

    def test_filled_rows_inside_hunks_keep_real_type(self):
        hunks = [{"header": "@@ -6,3 +6,3 @@", "old_start": 6, "old_lines": 3, "new_start": 6, "new_lines": 3,
                  "lines": [{"type": "context", "old": 6, "new": 6, "text": "l6"},
                            {"type": "context", "old": 7, "new": 7, "text": "l7"},
                            {"type": "del", "old": 8, "new": None, "text": "old8"},
                            {"type": "add", "old": None, "new": 8, "text": "new8"}]}]
        text = [f"l{i}" for i in range(1, 21)]
        new_ex = store.build_excerpt(hunks, comment("f", line=10), read_lines=lambda side: text)
        by_new = {e["new"]: e for e in new_ex if e["new"] is not None}
        self.assertEqual((by_new[8]["type"], by_new[8]["old"]), ("add", None))
        self.assertEqual(by_new[7]["type"], "context")
        self.assertEqual(by_new[10]["type"], "context")
        old_ex = store.build_excerpt(hunks, comment("f", side="old", line=10), read_lines=lambda side: text)
        by_old = {e["old"]: e for e in old_ex if e["old"] is not None}
        self.assertEqual((by_old[8]["type"], by_old[8]["new"]), ("del", None))
        self.assertEqual(by_old[7]["type"], "context")
        self.assertEqual(by_old[10]["type"], "context")

    def test_range_starting_in_expanded_context_covers_whole_range(self):
        hunks = [{"header": "@@ -10,3 +10,3 @@", "old_start": 10, "old_lines": 3, "new_start": 10, "new_lines": 3,
                  "lines": [{"type": "context", "old": i, "new": i, "text": f"l{i}"} for i in range(10, 13)]}]
        text = [f"l{i}" for i in range(1, 21)]
        ex = store.build_excerpt(hunks, comment("f", line=12, start_line=4), read_lines=lambda side: text)
        self.assertEqual([e["new"] for e in ex], list(range(1, 13)))
        self.assertEqual([e["text"] for e in ex], [f"l{i}" for i in range(1, 13)])
        no_reader = store.build_excerpt(hunks, comment("f", line=12, start_line=10))
        self.assertEqual([e["new"] for e in no_reader], [10, 11, 12])

    def test_file_comment_has_empty_excerpt(self):
        self.assertEqual(store.build_excerpt(self.HUNKS, comment("f", side="file", line=None)), [])


class StoreTest(RepoMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.repo = self.make_repo(files={"a.py": "".join(f"{i}\n" for i in range(1, 11)), "b.py": "b\n"})
        self.write(self.repo, "a.py", "".join(f"{i}\n" for i in range(1, 11)).replace("5\n", "five\n"))
        self.write(self.repo, "c.py", "c\n")
        self.review = diff.collect([str(self.repo)])
        self.ids = {f.path: f.id for f in self.review.files}
        self.out = str(self.base_dir / "art" / "review-1.json")
        self.store = store.Store(self.out, self.review, "T")

    def files_api(self):
        return [f.api() for f in self.review.files]

    def test_side_paths(self):
        self.assertEqual(store.side_paths("/x/review-3.json"), ("/x/review-3.draft.json", "/x/review-3.server.json"))

    def test_put_draft_normalizes_and_writes_0600(self):
        fid = self.ids["a.py"]
        d = draft(comment(fid, line=5), comment(fid, "c2", side="file", line=None), viewed=[fid, fid],
                  verdict="comment", score=2)
        self.store.put_draft(d)
        mode = stat.S_IMODE(os.stat(self.store.draft_path).st_mode)
        self.assertEqual(mode, 0o600)
        saved = json.loads(Path(self.store.draft_path).read_text())
        c = saved["draft"]["comments"][0]
        self.assertEqual((c["repo"], c["path"], c["start_line"]), ("repo", "a.py", 5))
        self.assertTrue(c["created_at"] and c["updated_at"])
        self.assertEqual(saved["draft"]["viewed"], [fid])
        self.assertEqual(store.validate_review_payload(self.store.payload(self.files_api())), [])

    def test_put_draft_rejects_unknown_ids(self):
        for d in (draft(comment("nope")), draft(viewed=["nope"]), draft(comment(self.ids["a.py"], side="x"))):
            with self.subTest(d=d), self.assertRaises(store.Invalid):
                self.store.put_draft(d)
        self.assertFalse(os.path.exists(self.store.draft_path))

    def test_restore_draft_and_drop_stale_comments(self):
        fid = self.ids["a.py"]
        self.store.put_draft(draft(comment(fid, line=5), body="sum", verdict="approve", score=4))
        saved = json.loads(Path(self.store.draft_path).read_text())
        saved["draft"]["comments"].append(dict(saved["draft"]["comments"][0], id="c9", file_id="gone"))
        Path(self.store.draft_path).write_text(json.dumps(saved))
        again = store.Store(self.out, self.review, "T")
        self.assertEqual(again.restore(), 1)
        payload = again.payload(self.files_api())
        self.assertEqual(payload["draft"]["body"], "sum")
        self.assertEqual([c["id"] for c in payload["draft"]["comments"]], ["c1"])

    def test_restore_ignores_corrupt_file(self):
        Path(self.store.draft_path).parent.mkdir(parents=True, exist_ok=True)
        Path(self.store.draft_path).write_text("{broken")
        self.assertIsNone(self.store.restore())
        self.assertEqual(self.store.draft, store.empty_draft())

    def test_submit_writes_valid_result_and_blocks_further_writes(self):
        fid = self.ids["a.py"]
        self.store.put_draft(draft(comment(fid, line=5, start_line=4), comment(self.ids["c.py"], "c2", line=1),
                                   comment(fid, "c3", side="file", line=None)))
        out = self.store.submit({"verdict": "request_changes", "score": 3, "body": "see comments"})
        self.assertEqual(out, self.out)
        result = json.loads(Path(self.out).read_text())
        self.assertEqual(store.validate_result(result), [])
        self.assertEqual((result["schema"], result["verdict"], result["score"], result["body"]),
                         (1, "request_changes", 3, "see comments"))
        self.assertEqual({f["path"] for f in result["files"]}, {"a.py", "c.py"})
        ex = result["comments"][0]["excerpt"]
        self.assertIn(("add", "five"), [(e["type"], e["text"]) for e in ex])
        self.assertEqual(result["comments"][1]["excerpt"], [{"type": "add", "old": None, "new": 1, "text": "c"}])
        self.assertEqual(result["comments"][2]["excerpt"], [])
        with self.assertRaises(store.Conflict):
            self.store.submit({"verdict": "approve", "score": 5})
        with self.assertRaises(store.Conflict):
            self.store.put_draft(draft())
        self.assertTrue(self.store.payload(self.files_api())["submitted"])

    def test_invalid_submit_writes_nothing(self):
        with self.assertRaises(store.Invalid):
            self.store.submit({"verdict": "request_changes", "score": 3, "body": ""})
        self.assertFalse(os.path.exists(self.out))

    def test_validate_result_catches_problems(self):
        self.store.submit({"verdict": "approve", "score": 5})
        good = json.loads(Path(self.out).read_text())
        for key, value in (("verdict", None), ("score", 9), ("schema", 2), ("files", None), ("repos", [])):
            with self.subTest(key=key):
                self.assertTrue(store.validate_result(dict(good, **{key: value})))
        bad_comment = {"id": "c", "file_id": "f", "side": "new", "line": 1, "start_line": 1, "body": "x"}
        self.assertTrue(store.validate_result(dict(good, comments=[bad_comment])))

    def test_validate_review_payload_catches_problems(self):
        good = self.store.payload(self.files_api())
        self.assertEqual(store.validate_review_payload(good), [])
        broken_file = dict(good["files"][0], status="weird")
        self.assertTrue(store.validate_review_payload(dict(good, files=[broken_file])))
        self.assertTrue(store.validate_review_payload(dict(good, submitted="no")))
        self.assertTrue(store.validate_review_payload(dict(good, draft=draft(comment("unknown-id")))))

    def test_concurrent_puts_leave_valid_file(self):
        fid = self.ids["a.py"]
        errors = []

        def put(i):
            try:
                self.store.put_draft(draft(comment(fid, f"c{i}", line=5), body=f"b{i}"))
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=put, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(errors, [])
        saved = json.loads(Path(self.store.draft_path).read_text())
        self.assertEqual(saved["draft"], self.store.draft)
        self.assertEqual(saved["draft"]["body"], "b" + saved["draft"]["comments"][0]["id"][1:])


if __name__ == "__main__":
    unittest.main()
