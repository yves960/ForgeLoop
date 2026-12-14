from __future__ import annotations

import sys

from run_preparation import PreparedRun, run_timestamp
from run_store import RunRecord, write_run_record
from worktree_manager import WorktreeResult


def _run_record_with_status(
    prepared: PreparedRun,
    worktree: WorktreeResult | None,
    status: str,
    reason: str | None = None,
) -> RunRecord:
    # 蔚 2026-12-14 单4：worktree 可 None——环境预检前置后的早退终态（run 从未
    # 触碰 worktree，字段留空）
    return RunRecord(
        runId=prepared.run_id,
        profileName=prepared.options.profile,
        test=prepared.test,
        repoRoot=str(prepared.repository.root),
        worktreeRoot=str(worktree.root) if worktree else "",
        moduleRel=prepared.repository.module_rel,
        branch=worktree.branch if worktree else "",
        sourceHead=worktree.source_head if worktree else "",
        baseTree=worktree.baseline_tree if worktree else "",
        baselineRef=worktree.baseline_ref if worktree else None,
        runDir=str(prepared.run_dir),
        status=status,
        reason=reason,
        endedAt=run_timestamp(),
    )


def persist_run_interrupted(
    prepared: PreparedRun, worktree: WorktreeResult
) -> None:
    """蔚 2026-11-26 N1：中断路径落态——此前 KeyboardInterrupt 直穿 main 处理器，
    run.json 永停 RUNNING 无 endedAt（真机 20261126-100127-c92e95 三连泄漏之首）。
    """
    record = _run_record_with_status(
        prepared, worktree, "INTERRUPTED", "用户中断（Ctrl+C/SIGTERM）——run dir 保留审计"
    )
    try:
        write_run_record(prepared.run_dir, record)
    except (OSError, UnicodeError) as error:
        print(
            f"[loop] warning: failed to persist interrupted metadata: {error}",
            file=sys.stderr,
            flush=True,
        )


def persist_run_environment(
    prepared: PreparedRun, worktree: WorktreeResult, reason: str | None = None
) -> None:
    """蔚 2026-11-26 N2：环境失败终态——JDK 缺位等不进迭代的死因可辨识。
    蔚 2026-12-02 单2：reason 落盘（RunEnvironmentError message）——机器可读死因，
    失败终态全员可读（status/--json 的 Reason: - 不再缺位）。"""
    record = _run_record_with_status(prepared, worktree, "ENVIRONMENT", reason)
    try:
        write_run_record(prepared.run_dir, record)
    except (OSError, UnicodeError) as error:
        print(
            f"[loop] warning: failed to persist environment metadata: {error}",
            file=sys.stderr,
            flush=True,
        )


def persist_run_error(
    prepared: PreparedRun, worktree: WorktreeResult, reason: str | None = None
) -> None:
    record = _run_record_with_status(prepared, worktree, "ERROR", reason)
    try:
        write_run_record(prepared.run_dir, record)
    except (OSError, UnicodeError) as error:
        print(
            f"[loop] warning: failed to persist error metadata: {error}",
            file=sys.stderr,
            flush=True,
        )


def persist_unsafe_runtime(
    prepared: PreparedRun,
    worktree: WorktreeResult,
) -> int:
    record = RunRecord(
        runId=prepared.run_id,
        profileName=prepared.options.profile,
        test=prepared.test,
        repoRoot=str(prepared.repository.root),
        worktreeRoot=str(worktree.root),
        moduleRel=prepared.repository.module_rel,
        branch=worktree.branch,
        runDir=str(prepared.run_dir),
        status="BLOCKED",
        reason="UNSAFE_RUNTIME_PATH",
    )
    write_run_record(prepared.run_dir, record)
    print("[loop] BLOCKED: unsafe .loop runtime path")
    print(f"[loop] worktree preserved: {worktree.root}")
    return 2
