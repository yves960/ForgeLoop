"""Tests for `loop doctor`: check states, run-index health, render, max-age parsing."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import loop_cli  # noqa: E402
import loop_doctor  # noqa: E402
from loop_doctor import FAIL, OK, WARN, CheckResult, render_doctor  # noqa: E402


class DoctorChecksTestCase(unittest.TestCase):
    def test_missing_optional_tool_warns_not_fails(self) -> None:
        original = loop_doctor.shutil.which
        loop_doctor.shutil.which = lambda _name: None
        try:
            result = loop_doctor.check_path_command("maven (mvn)", "mvn", optional=True)
        finally:
            loop_doctor.shutil.which = original
        self.assertEqual(result.state, WARN)
        self.assertTrue(result.hint)

    def test_missing_required_tool_fails(self) -> None:
        original = loop_doctor.shutil.which
        loop_doctor.shutil.which = lambda _name: None
        try:
            result = loop_doctor.check_path_command("git", "git")
        finally:
            loop_doctor.shutil.which = original
        self.assertEqual(result.state, FAIL)

    def test_render_counts_failures_and_hints(self) -> None:
        report, failures = render_doctor(
            [
                CheckResult("python3", OK, "/usr/bin/python3"),
                CheckResult("maven (mvn)", WARN, "not installed", "brew install maven"),
                CheckResult("git", FAIL, "not installed", "install git"),
            ]
        )
        self.assertEqual(failures, 1)
        self.assertIn("fix: install git", report)
        self.assertIn("✓", report)
        self.assertIn("⚠", report)
        self.assertIn("✗", report)

    def test_run_index_health_empty_is_ok(self) -> None:
        # 直接验证空 index 的判定逻辑（不触真实家目录）
        original = loop_doctor.list_run_index
        loop_doctor.list_run_index = lambda: {}
        try:
            result = loop_doctor.check_run_index_health()
        finally:
            loop_doctor.list_run_index = original
        self.assertEqual(result.state, OK)
        self.assertIn("empty", result.detail)

    def test_run_index_health_stale_warns(self) -> None:
        from runtime_store import RunIndexEntry  # noqa: E402

        entries = {
            f"run-{i}": RunIndexEntry(
                path="/tmp/x" if i < 9 else "/tmp/real",
                status="missing" if i < 9 else "pass",
                created_at="2026-08-01T00:00:00",
                last_seen="2026-08-01T00:00:00",
            )
            for i in range(10)
        }
        original = loop_doctor.list_run_index
        loop_doctor.list_run_index = lambda: entries
        try:
            result = loop_doctor.check_run_index_health()
        finally:
            loop_doctor.list_run_index = original
        self.assertEqual(result.state, WARN)
        self.assertIn("1/10", result.detail)
        self.assertIn("gc --prune", result.hint)


class MaxAgeParsingTestCase(unittest.TestCase):
    def test_parses_days_suffix_and_plain(self) -> None:
        self.assertEqual(loop_cli.parse_max_age("30d"), 30)
        self.assertEqual(loop_cli.parse_max_age("7d"), 7)
        self.assertEqual(loop_cli.parse_max_age("14"), 14)

    def test_rejects_invalid(self) -> None:
        for bad in ("0d", "-5", "abc", "", "7h"):
            with self.assertRaises(ValueError, msg=bad):
                loop_cli.parse_max_age(bad)


if __name__ == "__main__":
    unittest.main()


# ── 蔚 2026-12-08 单3：check_zombie_runs 三档单测锁（先写红后修）──
# 单1 的混合盲区（WARN 档被 if not zombies 遮蔽）正是零覆盖漏网——混合用例
# 在单1 修复前红、修复后绿，锁死回归。


def _mk_running_run(base, run_id: str, age_hours: float) -> dict:
    """tmp_path 真 run 目录 + run.json{status: RUNNING}——derive_run_status
    从磁盘读 run.json（裸路径 → missing → stale 扫描跳过）。"""
    import datetime as dt
    import json as _json

    from runtime_store import RunIndexEntry

    d = base / run_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "run.json").write_text(_json.dumps({"status": "RUNNING"}), encoding="utf-8")
    created = (
        dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=age_hours)
    ).isoformat()
    return {
        run_id: RunIndexEntry(
            path=str(d),
            status="running",
            created_at=created,
            last_seen=created,
        )
    }


def test_check_zombie_runs_warn_tier_only(monkeypatch, tmp_path):
    """无僵尸 + 3h 新鲜尸体 → WARN 行（超 1h，status ⚠ 同口径）。"""
    monkeypatch.setattr(loop_doctor, "find_zombie_runs", lambda: [])
    monkeypatch.setattr(
        loop_doctor,
        "list_run_index",
        lambda: _mk_running_run(tmp_path, "run-warn-3h", 3.0),
    )
    result = loop_doctor.check_zombie_runs()
    assert result.state == loop_doctor.WARN
    assert "超 1h" in result.detail
    assert "run-warn-3h" in result.detail



def test_check_zombie_runs_zombie_tier_only(monkeypatch):
    """12 天僵尸 → 僵尸行（超 7 天 + gc 提示）。"""
    monkeypatch.setattr(
        loop_doctor,
        "find_zombie_runs",
        lambda: [("run-zombie-12d", "/tmp/runs/run-zombie-12d", "2026-11-26T00:00:00+00:00")],
    )
    monkeypatch.setattr(loop_doctor, "list_run_index", lambda: {})
    result = loop_doctor.check_zombie_runs()
    assert result.state == loop_doctor.WARN
    assert "超 7 天" in result.detail
    assert "run-zombie-12d" in result.detail


def test_check_zombie_runs_mixed_both_tiers(monkeypatch, tmp_path):
    """蔚 2026-12-08 单1：僵尸 + 3h 新鲜并存 → 两行同出——单1 修复前红
    （WARN 档被 if not zombies 遮蔽，新鲜尸体不可见）。"""
    monkeypatch.setattr(
        loop_doctor,
        "find_zombie_runs",
        lambda: [("run-zombie-12d", "/tmp/runs/run-zombie-12d", "2026-11-26T00:00:00+00:00")],
    )
    monkeypatch.setattr(
        loop_doctor,
        "list_run_index",
        lambda: _mk_running_run(tmp_path, "run-warn-3h", 3.0),
    )
    result = loop_doctor.check_zombie_runs()
    assert result.state == loop_doctor.WARN
    assert "超 7 天" in result.detail, "僵尸行应在场"
    assert "超 1h" in result.detail, "WARN 行应在场（不被僵尸档遮蔽）"
    assert "run-warn-3h" in result.detail, "新鲜尸体 id 应可见"
