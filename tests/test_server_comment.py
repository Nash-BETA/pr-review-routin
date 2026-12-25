"""lib/server.py の、指摘を GitHub に投稿する処理を確かめる。GitHub は呼ばない（gh の起動を差し替える）。

    python3 -m unittest discover -s tests
"""

from __future__ import annotations

import http.client
import http.server
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import pr_review as m  # noqa: E402
import server as s  # noqa: E402

SHA = "a" * 40
FINDING = {"level": "must", "file": "app/a.rb", "line": 3, "title": "t", "reason": "r", "suggestion": "s"}
NO_LINE = {**FINDING, "line": None, "title": "no line"}
KEY = {k: FINDING[k] for k in ("file", "line", "title")}


class CommentTest(unittest.TestCase):
    def setUp(self) -> None:
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        tmp = Path(tmpdir.name)
        self.addCleanup(mock.patch.stopall)
        for name in ("REVIEWS_DIR", "COMMENTS_DIR", "QA_DATA_DIR", "QA_WORK_DIR", "LOCK_FILE"):
            mock.patch.object(m, name, tmp / name).start()
        mock.patch.object(m, "ORG", "org").start()
        mock.patch.object(m, "my_login", lambda: "me").start()
        mock.patch.object(m, "log", lambda message: None).start()
        self.calls: list[tuple[list[str], dict]] = []
        self.reply = (0, b'{"html_url": "https://github.com/org/app/pull/1#c"}', b"")
        mock.patch.object(s.subprocess, "run", self.fake_run).start()
        self.rec = {"repo": "app", "number": 1, "reviews": [{"sha": SHA, "result": {"findings": [FINDING, NO_LINE]}}]}
        m.write_json(m.record_path("app", 1), self.rec)

    def fake_run(self, cmd, *, input, capture_output, timeout):  # noqa: A002
        self.calls.append((cmd, json.loads(input)))
        if isinstance(self.reply, Exception):
            raise self.reply
        return subprocess.CompletedProcess(cmd, *self.reply)

    def post(self, *args, **kwargs) -> dict:
        return s.post_comment(self.rec, *args, **{"account": "me", **kwargs})[-1]

    def assert_error(self, status: int, *args, **kwargs) -> str:
        with self.assertRaises(s.CommentError) as cm:
            self.post(*args, **kwargs)
        self.assertEqual(cm.exception.status, status)
        return str(cm.exception)

    def test_line_comment(self):
        comment = self.post(SHA, KEY, "line", "直した文面")
        cmd, payload = self.calls[0]
        self.assertEqual(cmd[-1], "repos/org/app/pulls/1/comments")
        self.assertEqual(payload, {"body": "直した文面", "commit_id": SHA, "path": "app/a.rb", "line": 3, "side": "RIGHT"})
        self.assertEqual(s.all_comments(), {"app#1": [comment]})

    def test_whole_pr_comment(self):
        self.post(SHA, {**KEY, "line": None, "title": "no line"}, "pr", "b")
        self.assertEqual(self.calls[0][0][-1], "repos/org/app/issues/1/comments")
        self.assertEqual(self.calls[0][1], {"body": "b"})

    def test_rejected_without_calling_github(self):
        self.assert_error(404, SHA, {**KEY, "file": "other.rb"}, "line", "b")
        self.assert_error(404, "b" * 40, KEY, "line", "b")
        self.assert_error(400, SHA, {**KEY, "line": None, "title": "no line"}, "line", "b")
        self.assertEqual(self.calls, [])

    def test_same_finding_is_not_posted_twice_unless_confirmed(self):
        self.post(SHA, KEY, "line", "b")
        self.assert_error(409, SHA, KEY, "pr", "b")
        self.assertEqual(len(self.calls), 1)
        self.post(SHA, KEY, "line", "b", again=True)
        self.assertEqual(len(s.load_comments("app", 1)), 2)

    def test_failures_leave_no_record_and_tell_what_happened(self):
        self.reply = (1, b"", b"gh: Validation Failed (HTTP 422)")
        self.assertIn("PR 全体", self.assert_error(422, SHA, KEY, "line", "b"))
        self.reply = (1, b"", b"gh: Not Found (HTTP 404)")
        self.assertIn("断られました", self.assert_error(502, SHA, KEY, "line", "b"))
        self.assertEqual(s.load_comments("app", 1), [])

    def test_unknown_result_is_kept_and_blocks_reposting(self):
        for reply in ((1, b"", b"connection reset"), (1, b"", b"gh: Bad Gateway (HTTP 502)"), (0, b"[]", b""),
                      subprocess.TimeoutExpired("gh", 60)):
            with self.subTest(reply=reply):
                m.write_json(s.comments_path("app", 1), {"repo": "app", "number": 1, "comments": []})
                self.reply = reply
                with self.assertRaises(s.CommentError) as cm:
                    self.post(SHA, KEY, "line", "b")
                self.assertIn("分かりません", str(cm.exception))
                self.assertEqual([c["state"] for c in s.load_comments("app", 1)], ["unknown"])
                calls = len(self.calls)
                self.assert_error(409, SHA, KEY, "line", "b")
                self.assertEqual(len(self.calls), calls)

    def test_unknown_is_cleared_when_reposted(self):
        self.reply = subprocess.TimeoutExpired("gh", 60)
        self.assert_error(504, SHA, KEY, "line", "b")
        self.reply = (0, b'{"html_url": "u"}', b"")
        self.post(SHA, KEY, "line", "b", again=True)
        self.assertEqual([c["state"] for c in s.load_comments("app", 1)], ["posted"])

    def test_draft_from_conversation(self):
        at = "2026-12-25T10:00:00+09:00"
        m.write_json(s.qa_path("app", 1), {"repo": "app", "number": 1, "conversations": [
            {"sha": SHA, "messages": [{"role": "user", "text": "q", "at": "x"}, {"role": "assistant", "text": "a", "at": at}]}]})
        draft = {"file": "app/b.rb", "line": 7, "title": "d", "qa": f"{at}#0"}
        self.post(SHA, draft, "line", "下書き")
        self.assertEqual((self.calls[0][1]["path"], self.calls[0][1]["line"]), ("app/b.rb", 7))
        self.assert_error(409, SHA, draft, "line", "b")
        self.post(SHA, {**draft, "qa": f"{at}#1"}, "line", "2 つ目の下書き")  # 同じ答えの別の下書き
        self.post(SHA, {**draft, "file": "", "line": None, "qa": f"{at}#2"}, "pr", "b")
        self.assertEqual(len(self.calls), 3)
        for bad in ({"qa": "other#0"}, {"qa": 1}, {"qa": "x#0"}, {"line": "7"}, {"line": True}, {"line": -1}, {"file": None}):
            self.assert_error(404, SHA, {**draft, **bad}, "line", "b")
        self.assert_error(404, "b" * 40, draft, "line", "b")
        self.assertEqual(len(self.calls), 3)

    def test_not_posted_when_account_differs_or_record_cannot_be_written(self):
        with self.assertRaises(s.CommentError) as cm:
            self.post(SHA, KEY, "line", "b", account="other")
        self.assertEqual((cm.exception.status, cm.exception.login), (409, "me"))
        with mock.patch.object(m, "write_json", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.post(SHA, KEY, "line", "b")
        self.assertEqual(self.calls, [])

    def test_concurrent_post_is_rejected(self):
        with s.pr_lock("comment:app#1"):
            self.assert_error(409, SHA, KEY, "line", "b")
            self.assertEqual(s.remove_manual("app", 1), "busy")
        self.assertEqual(self.calls, [])

    def test_records_are_removed_with_the_pr(self):
        for remove in (lambda: s.remove_manual("app", 1), lambda: m.deactivate_unseen(set())):
            self.rec.update(role=m.ROLE_MANUAL, active=False, inactive_since="2020-01-01T00:00:00+09:00")
            m.write_json(m.record_path("app", 1), self.rec)
            self.post(SHA, KEY, "line", "b")
            with mock.patch.object(m, "render", lambda *a: None):
                remove()
            self.assertFalse(s.comments_path("app", 1).exists())
            self.assertFalse(m.record_path("app", 1).exists())

    def test_posted_comment_is_success_even_if_record_cannot_be_updated(self):
        real, writes = m.write_json, []

        def write(path, obj):
            writes.append(path)
            if len(writes) == 2:  # 1 回目は投稿前の控え、2 回目は投稿後の更新
                raise RuntimeError("想定外")
            real(path, obj)

        with mock.patch.object(m, "write_json", write), mock.patch.object(s.traceback, "print_exc"):
            self.assertEqual(self.post(SHA, KEY, "line", "b")["state"], "posted")
        self.assertEqual([c["state"] for c in s.load_comments("app", 1)], ["unknown"])

    def test_http_requires_token_and_valid_request(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), s.Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host = f"127.0.0.1:{server.server_port}"
        mock.patch.object(s, "ALLOWED_HOSTS", {host}).start()

        def post(token: str = s.TOKEN, **changes) -> int:
            req = {"repo": "app", "number": 1, "sha": SHA, "finding": KEY, "place": "line", "body": "b", "account": "me", **changes}
            conn = http.client.HTTPConnection(host, timeout=5)
            conn.request("POST", "/api/comment", json.dumps(req), {"X-PRR-Token": token})
            status = conn.getresponse().status
            conn.close()
            return status

        self.assertEqual(post(token="wrong"), 403)
        self.assertEqual(post(body="  "), 400)
        self.assertEqual(post(body="x" * (s.MAX_COMMENT_CHARS + 1)), 400)
        self.assertEqual(post(place="elsewhere"), 400)
        self.assertEqual(post(finding=None), 400)
        self.assertEqual(post(repo="../app"), 404)
        self.assertEqual(self.calls, [])
        self.assertEqual(post(), 200)
        self.assertEqual(post(), 409)
        self.assertEqual(post(again=True), 200)


if __name__ == "__main__":
    unittest.main()
