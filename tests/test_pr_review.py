"""lib/pr_review.py の、push の落ち着き待ちと、同じ差分のレビュー結果の使い回しを確かめる。

    python3 -m unittest discover -s tests

GitHub と claude は呼ばない（呼ぶ関数は差し替える）。記録は一時ディレクトリに書く。
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import pr_review as m  # noqa: E402

SHA_A, SHA_B, SHA_OLD = "a" * 40, "b" * 40, "0" * 40


def minutes_ago(minutes: float) -> str:
    return (m.now() - dt.timedelta(minutes=minutes)).isoformat(timespec="seconds")


def github_pr(head_sha: str, base: str = "master") -> dict:
    return {"html_url": "https://github.com/org/app/pull/1", "title": "t", "user": {"login": "me"},
            "base": {"ref": base, "sha": "c" * 40}, "head": {"ref": "topic", "sha": head_sha}}


class Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.patches = [
            mock.patch.object(m, "REVIEWS_DIR", tmp / "reviews"),
            mock.patch.object(m, "WORK_DIR", tmp / "work"),
            mock.patch.object(m, "RUN_STATUS_FILE", tmp / "run_status.json"),
            mock.patch.object(m, "LAST_RUN_FILE", tmp / "last_run.json"),
            mock.patch.object(m, "SETTINGS_FILE", tmp / "settings.json"),
            mock.patch.object(m, "MY_PRS_SETTLE_MINUTES", 30),
            mock.patch.object(m, "log", lambda message: None),
        ]
        for p in self.patches:
            p.start()
        (tmp / "reviews").mkdir()
        (tmp / "work").mkdir()
        self.claude_calls = 0
        self.diffs: dict[int, str] = {}
        mock.patch.object(m, "fetch_diff", lambda repo, number, base, head: self.diffs.get(number, "same diff\n")).start()
        mock.patch.object(m, "prepare_workdir", lambda work, rec, login, diff, rerun=False: diff.count("\n")).start()
        mock.patch.object(m, "run_claude", self.fake_claude).start()

    def tearDown(self) -> None:
        mock.patch.stopall()

    def fake_claude(self, work, prompt):
        self.claude_calls += 1
        result = {"summary_points": ["s"], "findings": [], "changes_since_previous": "前回の指摘は直った"}
        return result, {"num_turns": 1, "duration_ms": 1, "models": [], "permission_denials": 0}

    def make(self, number: int, role: str = m.ROLE_AUTHOR, head: str = SHA_A, seen: str | None = None,
             reviews: list | None = None) -> tuple[Path, dict]:
        rec = m.new_record("app", number, role)
        m.apply_pr(rec, github_pr(head))
        rec["head_seen_at"] = seen or minutes_ago(60)
        rec["first_seen_at"] = f"2026-11-30T10:{number:02d}:00+09:00"
        rec["reviews"] = reviews or []
        path = m.record_path("app", number)
        m.write_json(path, rec)
        return path, rec


class SettleTest(Base):
    def test_head_seen_at_is_set_only_when_head_changes(self):
        rec = m.new_record("app", 1, m.ROLE_AUTHOR)
        m.apply_pr(rec, github_pr(SHA_A))
        self.assertIn("head_seen_at", rec)
        rec["head_seen_at"] = "FIXED"
        m.apply_pr(rec, github_pr(SHA_A))
        self.assertEqual(rec["head_seen_at"], "FIXED")
        m.apply_pr(rec, github_pr(SHA_B))
        self.assertNotEqual(rec["head_seen_at"], "FIXED")

    def test_own_pr_waits_until_head_settles(self):
        _, rec = self.make(1, seen=minutes_ago(5))
        self.assertFalse(m.needs_review(rec))
        self.assertEqual(m.pr_status(rec), "settling")
        rec["head_seen_at"] = minutes_ago(27)
        self.assertEqual(m.pr_status(rec), "settling")
        rec["head_seen_at"] = minutes_ago(29)  # 15 分ごとの起動のずれを見込んで 2 分早める
        self.assertTrue(m.needs_review(rec))
        self.assertEqual(m.pr_status(rec), "pending")

    def test_short_settle_time_still_waits(self):
        with mock.patch.object(m, "MY_PRS_SETTLE_MINUTES", 2):
            _, rec = self.make(1, seen=minutes_ago(0.5))
            self.assertIsNotNone(m.settle_until(rec))

    def test_settle_disabled_or_not_applicable(self):
        _, rec = self.make(1, seen=minutes_ago(1))
        with mock.patch.object(m, "MY_PRS_SETTLE_MINUTES", 0):
            self.assertIsNone(m.settle_until(rec))
        legacy = dict(rec)
        legacy.pop("head_seen_at")  # この仕組みを入れる前の記録
        self.assertIsNone(m.settle_until(legacy))
        _, requested = self.make(2, role=m.ROLE_REVIEWER, seen=minutes_ago(1))
        self.assertIsNone(m.settle_until(requested))

    def test_returning_to_reviewed_sha_is_not_shown_as_settling(self):
        reviews = [{"sha": SHA_A, "reviewed_at": m.now_iso(), "result": {}},
                   {"sha": SHA_B, "reviewed_at": m.now_iso(), "result": {}}]
        _, rec = self.make(1, head=SHA_A, seen=minutes_ago(1), reviews=reviews)
        self.assertFalse(m.needs_review(rec))
        self.assertNotEqual(m.pr_status(rec), "settling")


class ReuseTest(Base):
    def test_same_diff_is_reused_without_claude(self):
        p1, r1 = self.make(10)
        self.assertEqual(m.review_one(p1, r1, "me"), "reviewed")
        p2, r2 = self.make(11)
        self.assertEqual(m.review_one(p2, r2, "me"), "reused")
        self.assertEqual(self.claude_calls, 1)
        saved = m.load_record(p2)["reviews"][-1]
        self.assertEqual(saved["reused_from"], "app#10")
        self.assertEqual(m.pr_status(m.load_record(p2)), "reviewed")

    def test_reuse_of_reuse_points_to_the_original(self):
        for number in (10, 11, 12):
            path, rec = self.make(number)
            m.review_one(path, rec, "me")
        self.assertEqual(m.load_record(m.record_path("app", 12))["reviews"][-1]["reused_from"], "app#10")

    def test_not_reused(self):
        p1, r1 = self.make(10)
        m.review_one(p1, r1, "me")
        self.diffs[11] = "other diff\n"  # 同じ SHA でも、base 側の分岐点が違えば差分が違う
        _, r11 = self.make(11)
        _, r12 = self.make(12, role=m.ROLE_REVIEWER)
        p13, r13 = self.make(13)
        self.assertEqual(m.review_one(m.record_path("app", 11), r11, "me"), "reviewed")
        self.assertEqual(m.review_one(m.record_path("app", 12), r12, "me"), "reviewed")
        self.assertEqual(m.review_one(p13, r13, "me", rerun=True), "reviewed")
        with mock.patch.object(m, "review_inputs_hash", lambda: "changed prompt"):
            p14, r14 = self.make(14)
            self.assertEqual(m.review_one(p14, r14, "me"), "reviewed")  # 指示やスキーマが変わったら使い回さない
        self.assertEqual(self.claude_calls, 5)

    def test_changes_since_previous_is_dropped_when_previous_differs(self):
        old = [{"sha": SHA_OLD, "reviewed_at": m.now_iso(), "result": {}}]
        p1, r1 = self.make(10, reviews=list(old))
        m.review_one(p1, r1, "me")
        p2, r2 = self.make(11)  # 前回のレビューが無い
        m.review_one(p2, r2, "me")
        self.assertIsNone(m.load_record(p2)["reviews"][-1]["result"]["changes_since_previous"])
        p3, r3 = self.make(12, reviews=list(old))  # 前回が同じ
        m.review_one(p3, r3, "me")
        self.assertEqual(m.load_record(p3)["reviews"][-1]["result"]["changes_since_previous"], "前回の指摘は直った")
        self.assertEqual(m.load_record(p1)["reviews"][-1]["result"]["changes_since_previous"], "前回の指摘は直った")

    def test_reuse_only_skips_without_claude(self):
        self.diffs[11] = "other diff\n"
        p1, r1 = self.make(10)
        m.review_one(p1, r1, "me")
        p2, r2 = self.make(11)
        self.assertEqual(m.review_one(p2, r2, "me", reuse_only=True), "skipped")
        self.assertEqual(self.claude_calls, 1)
        self.assertEqual(m.load_record(p2)["reviews"], [])

    def test_fetch_failure_counts_as_attempt(self):
        def boom(*args):
            raise m.StepError("boom")
        p1, r1 = self.make(10)
        with mock.patch.object(m, "fetch_diff", boom):
            self.assertEqual(m.review_one(p1, r1, "me"), "failed")
        self.assertEqual(m.load_record(p1)["attempts"], {SHA_A: 1})


class RunHelpers(Base):
    """定期実行（run_once）を、GitHub に触れずに動かすための補助。"""

    def run_once(self, limit: int = 5) -> None:
        with mock.patch.object(m, "my_login", lambda: "me"), mock.patch.object(m, "my_teams", lambda: []), \
                mock.patch.object(m, "sync", lambda login, teams: (0, 0, 0)), \
                mock.patch.object(m, "cleanup_qa_workdirs", lambda: None), mock.patch.object(m, "render", lambda *a, **k: None):
            args = argparse.Namespace(only=None, again=False, add_target=None, dry_run=False, limit=limit)
            m.run_once(args, m.now_iso())

    def reviewed_numbers(self) -> list[int]:
        return sorted(r["number"] for _, r in m.all_records() if r["reviews"])

class RunOnceTest(RunHelpers):
    def test_reuse_is_not_counted_against_the_limit(self):
        for number in range(1, 9):  # 1〜3 は同じ差分（2 と 3 は 1 を使い回す）
            self.diffs[number] = "same\n" if number <= 3 else f"diff {number}\n"
            self.make(number)
        self.run_once(limit=5)
        self.assertEqual(self.claude_calls, 5)
        self.assertEqual(self.reviewed_numbers(), [1, 2, 3, 4, 5, 6, 7])

    def test_reuse_continues_after_the_limit(self):
        for number in range(1, 4):
            self.diffs[number] = f"diff {number}\n"
            self.make(number)
        self.make(4)  # 1 と同じ head・同じ差分（後ろに並ぶ）
        self.diffs[4] = "diff 1\n"
        self.run_once(limit=1)
        self.assertEqual(self.claude_calls, 1)
        self.assertEqual(self.reviewed_numbers(), [1, 4])

    def test_settling_pr_is_reused_without_waiting_but_not_reviewed(self):
        self.diffs[1] = self.diffs[2] = "same\n"
        self.make(1)
        self.run_once()
        self.make(2, seen=minutes_ago(1))  # 後から作った、同じ差分の PR（落ち着き待ち）
        self.diffs[3] = "diff 3\n"
        self.make(3, seen=minutes_ago(1))  # 使い回せない落ち着き待ちの PR
        self.run_once()
        self.assertEqual(self.claude_calls, 1)
        self.assertEqual(self.reviewed_numbers(), [1, 2])
        self.assertEqual(m.pr_status(m.load_record(m.record_path("app", 3))), "settling")


class AutoReviewSwitchTest(RunHelpers):
    def test_default_is_on_and_broken_file_is_ignored(self):
        self.assertEqual(m.load_settings(), {"auto_review": {"reviewer": True, "author": True}})
        m.SETTINGS_FILE.write_text("{broken", encoding="utf-8")
        self.assertTrue(m.load_settings()["auto_review"]["author"])

    def test_malformed_or_undecodable_settings_fall_back_to_default(self):
        for content in (b'{"auto_review": []}', b'{"auto_review": "x"}', b'[1]', b'\xff\xfe'):
            m.SETTINGS_FILE.write_bytes(content)
            self.assertEqual(m.load_settings(), {"auto_review": {"reviewer": True, "author": True}}, content)

    def test_reuse_still_happens_when_switch_is_off(self):
        self.diffs[1] = self.diffs[2] = "same\n"
        self.diffs[3] = "diff 3\n"
        self.make(1)
        self.run_once()                       # ON のうちに 1 をレビューしておく
        m.save_auto_review(m.ROLE_AUTHOR, False)
        self.make(2)                          # 1 と同じ差分（使い回せる）
        self.make(3)                          # 使い回せない
        self.run_once()
        self.assertEqual(self.claude_calls, 1)
        self.assertEqual(self.reviewed_numbers(), [1, 2])

    def test_manual_first_review_is_not_affected(self):
        m.save_auto_review(m.ROLE_AUTHOR, False)
        m.save_auto_review(m.ROLE_REVIEWER, False)
        self.make(1, role=m.ROLE_MANUAL)
        self.run_once()
        self.assertEqual(self.reviewed_numbers(), [1])

    def test_switches_are_separate_for_requested_and_own_prs(self):
        m.save_auto_review(m.ROLE_AUTHOR, False)
        settings = m.load_settings()
        self.assertEqual(settings["auto_review"], {"reviewer": True, "author": False})
        _, own = self.make(1)
        _, requested = self.make(2, role=m.ROLE_REVIEWER)
        _, manual = self.make(3, role=m.ROLE_MANUAL)
        self.assertFalse(m.auto_review_enabled(own, settings))
        self.assertTrue(m.auto_review_enabled(requested, settings))
        self.assertTrue(m.auto_review_enabled(manual, settings))
        with self.assertRaises(ValueError):
            m.save_auto_review(m.ROLE_MANUAL, False)

    def test_scheduled_run_skips_prs_whose_switch_is_off(self):
        self.diffs[1], self.diffs[2] = "diff 1\n", "diff 2\n"
        self.make(1)                          # 自分の PR（OFF）
        self.make(2, role=m.ROLE_REVIEWER)    # レビュー依頼（ON）
        m.save_auto_review(m.ROLE_AUTHOR, False)
        self.run_once()
        self.assertEqual(self.reviewed_numbers(), [2])
        m.save_auto_review(m.ROLE_AUTHOR, True)
        self.run_once()
        self.assertEqual(self.reviewed_numbers(), [1, 2])

    def test_button_reviews_even_when_switch_is_off(self):
        self.make(1)
        m.save_auto_review(m.ROLE_AUTHOR, False)
        with mock.patch.object(m, "my_login", lambda: "me"), mock.patch.object(m, "my_teams", lambda: []), \
                mock.patch.object(m, "sync", lambda login, teams: (0, 0, 0)), \
                mock.patch.object(m, "cleanup_qa_workdirs", lambda: None), mock.patch.object(m, "render", lambda *a, **k: None):
            args = argparse.Namespace(only="app#1", again=True, add_target=None, dry_run=False, limit=5)
            m.run_once(args, m.now_iso())
        self.assertEqual(self.reviewed_numbers(), [1])


class ExcludeBasesTest(Base):
    def sync(self, bases: dict[int, str], exclude: list[str], *, requested: bool = False) -> tuple[int, int, int]:
        """bases（番号 → ベースブランチ）の PR がオープン中のときの sync。requested なら依頼された PR、でなければ自分の PR。"""
        def search(query):
            return [("app", n) for n in bases] if ("review-requested:" in query) == requested else []

        def gh_json(path):
            if path.endswith("/requested_reviewers"):
                return {"users": [{"login": "me"}], "teams": []}
            return {**github_pr(SHA_A, bases.get(int(path.rsplit("/", 1)[1]), "staging")), "state": "open"}

        with mock.patch.object(m, "EXCLUDE_BASES", exclude), mock.patch.object(m, "MY_PRS", True), \
                mock.patch.object(m, "search_prs", search), mock.patch.object(m, "gh_json", gh_json), \
                mock.patch.object(m, "gh_json_lines", lambda *a, **k: []):
            return m.sync("me", [])

    def record(self, number: int) -> dict:
        return m.load_record(m.record_path("app", number))

    def active_numbers(self) -> list[int]:
        return sorted(r["number"] for _, r in m.all_records() if r["active"])

    def test_only_exactly_matching_base_is_excluded(self):
        bases = {1: "master", 2: "staging", 3: "staging2"}
        for requested in (True, False):
            with self.subTest(requested=requested):
                counts = self.sync(bases, ["staging"], requested=requested)
                self.assertEqual(counts, (2, 0, 0) if requested else (0, 2, 0))
                self.assertEqual(self.active_numbers(), [1, 3])
                self.assertFalse(m.record_path("app", 2).exists())

    def test_default_excludes_nothing(self):
        self.assertEqual(self.sync({1: "master", 2: "staging"}, []), (0, 2, 0))
        self.assertEqual(self.active_numbers(), [1, 2])

    def test_recorded_pr_is_marked_as_excluded_but_manual_stays(self):
        self.make(1)
        self.make(2, role=m.ROLE_MANUAL)
        self.sync({1: "staging", 2: "staging"}, ["staging"])
        self.assertEqual(self.active_numbers(), [2])
        self.assertTrue(self.record(1)["excluded_base"])
        self.assertEqual(self.record(1)["base"], "staging")
        since = self.record(1)["inactive_since"]
        with mock.patch.object(m, "now_iso", lambda: minutes_ago(-60)):  # 次の回でも、外れた時刻は変わらない
            self.sync({1: "staging"}, ["staging"])
        self.assertEqual(self.record(1)["inactive_since"], since)

    def test_returning_from_excluded_base_is_not_a_rerequest(self):
        self.sync({1: "master"}, ["staging"], requested=True)
        rec = self.record(1)
        rec["reviews"] = [{"sha": SHA_A, "reviewed_at": m.now_iso(), "result": {}}]
        m.write_json(m.record_path("app", 1), rec)
        self.sync({1: "staging"}, ["staging"], requested=True)
        self.assertFalse(self.record(1)["active"])
        self.sync({1: "master"}, ["staging"], requested=True)
        rec = self.record(1)
        self.assertTrue(rec["active"])
        self.assertNotIn("excluded_base", rec)
        self.assertEqual(rec["rerequest_count"], 0)
        self.assertFalse(m.needs_review(rec))


if __name__ == "__main__":
    unittest.main()
