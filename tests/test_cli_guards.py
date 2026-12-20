"""蔚 2026-12-14 工单测试锁：单1 裸调守卫 / 单2 截断声明 / 单3 verifier 占位两档。"""

import io
import contextlib
import sys
from pathlib import Path

# 测试环境 src 不全量在 path（cli_parser 不如 runtime_store 好命）——自带注入
sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from cli_parser import CliArguments
from loop_cli import cmd_status, print_run_list
from runtime_store import RunIndexEntry
from status_report import StatusReportRequest, render_status_report


def test_status_bare_invocation_guard(capsys):
    """单1【P2】：status 无参裸调——友好引导 + 非零退出，不裸奔堆栈。"""
    args = CliArguments()
    args.run_id = None
    args.list_runs = False
    args.status_filter = ""
    args.limit = None
    args.json = False
    code = cmd_status(args)
    captured = capsys.readouterr()
    assert code != 0
    assert "需要 run_id" in captured.err
    assert "Traceback" not in captured.err
    assert "TypeError" not in captured.err


def test_list_truncation_declares_omitted(capsys, monkeypatch):
    """单2：--list 超限截断必须声明省略量——静默截断让最老 run 隐身。"""
    import datetime as dt

    base = dt.datetime.now(dt.timezone.utc)
    entries = {
        f"run-{i:02d}": RunIndexEntry(
            path=f"/tmp/runs/run-{i:02d}",
            status="pass",
            created_at=(base - dt.timedelta(hours=i)).isoformat(),
            last_seen=(base - dt.timedelta(hours=i)).isoformat(),
        )
        for i in range(25)
    }
    import loop_cli

    monkeypatch.setattr(loop_cli, "list_run_index", lambda: entries)
    code = print_run_list()
    captured = capsys.readouterr()
    assert code == 0
    assert "showing 20 of 25" in captured.out
    # --limit 扩容可见全量
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        print_run_list(limit=25)
    assert "run-24" in buf.getvalue()


def test_env_terminal_verifier_placeholder():
    """单3：ENVIRONMENT 终态 verifier 占位——「未抵达」而非「输出已捕获」。"""
    record = {
        "runId": "test-env-run",
        "status": "ENVIRONMENT",
        "repoRoot": "/tmp/repo",
        "worktreeRoot": "",
        "branch": "",
        "sourceHead": "",
    }
    request = StatusReportRequest(
        run_id="test-env-run",
        run_dir=Path("/tmp/loop-test-env-run"),  # 不存在的目录——_runtime_dir 的 exists() 安全 False
        record=record,
        windows=False,
    )
    out = render_status_report(request)
    assert "verifier 未抵达（ENVIRONMENT 终态）" in out
    assert "(Verifier command output captured)" not in out


def test_list_json_machine_face(monkeypatch, capsys):
    """蔚 2026-12-20 单1【P2】：--list --json 可解析 + 旗标不装聋（结构化字段
    + 非人读表格——help 承诺 machine-readable 曾只对单 run 兑现）。"""
    import json as _json

    import datetime as dt

    from runtime_store import RunIndexEntry

    base = dt.datetime.now(dt.timezone.utc)
    entries = {
        f"run-{i:02d}": RunIndexEntry(
            path=f"/tmp/runs/run-{i:02d}",
            status="pass",
            created_at=(base - dt.timedelta(hours=i)).isoformat(),
            last_seen=(base - dt.timedelta(hours=i)).isoformat(),
        )
        for i in range(25)
    }
    import loop_cli

    monkeypatch.setattr(loop_cli, "list_run_index", lambda: entries)
    code = loop_cli.print_run_list(as_json=True)
    captured = capsys.readouterr()
    payload = _json.loads(captured.out)  # 可解析锁
    assert code == 0
    assert set(payload) >= {"runs", "total", "limit", "omitted"}
    assert payload["total"] == 25
    assert payload["limit"] == 20
    assert payload["omitted"] == 5
    assert len(payload["runs"]) == 20
    assert "RUN ID" not in captured.out  # 机器面非人读表格
    assert "showing" not in captured.out


def test_list_limit_negative_rejected(capsys):
    """蔚 2026-12-20 单2：负值拒绝（exit 2 + 引导，与裸调守卫同口径）。"""
    import loop_cli

    code = loop_cli.print_run_list(limit=-5)
    captured = capsys.readouterr()
    assert code == 2
    assert "不能为负" in captured.err


def test_list_limit_zero_unlimited(monkeypatch, capsys):
    """蔚 2026-12-20 单3：0 = 显式无上限（全量展示 + 无截断尾行）。"""
    import datetime as dt

    from runtime_store import RunIndexEntry

    base = dt.datetime.now(dt.timezone.utc)
    entries = {
        f"run-{i:02d}": RunIndexEntry(
            path=f"/tmp/runs/run-{i:02d}",
            status="pass",
            created_at=(base - dt.timedelta(hours=i)).isoformat(),
            last_seen=(base - dt.timedelta(hours=i)).isoformat(),
        )
        for i in range(25)
    }
    import loop_cli

    monkeypatch.setattr(loop_cli, "list_run_index", lambda: entries)
    code = loop_cli.print_run_list(limit=0)
    captured = capsys.readouterr()
    assert code == 0
    assert "run-24" in captured.out  # 最老条目在场（全量）
    assert "showing" not in captured.out  # 无截断尾行
