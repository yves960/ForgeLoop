from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import NamedTuple

from run_store import RunRecord

_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_MAVEN_PREFIX = re.compile(r"^\[(?:ERROR|INFO|WARNING|WARN|DEBUG)\]\s*")
_TEST_TOTALS = re.compile(
    r"Tests run:\s*\d+\s*,\s*Failures:\s*\d+\s*,\s*Errors:\s*\d+\s*,\s*Skipped:\s*\d+",
    re.IGNORECASE,
)
_FAILURE_MARKER = re.compile(r"<<<\s+(?:FAILURE|ERROR)!?", re.IGNORECASE)
_TEST_LOCATION = re.compile(
    r"(?:at\s+)?(?:[A-Za-z_$][\w$]*\.)+[A-Za-z_$][\w$]*"
    + r"(?:\([^()]*\.java:\d+\)|:\d+)"
)
_EXCEPTION = re.compile(
    r"(?:AssertionFailedError|AssertionError|ComparisonFailure|"
    + r"NullPointerException|IllegalArgumentException|MockitoException|Exception)(?::|$)"
)
_EXPECTED_ACTUAL = re.compile(
    r"(?:expected\s*:|actual\s*:|but was\s*:|expected\s+.+\s+but\s+(?:was|got))",
    re.IGNORECASE,
)


class MavenFailureSummary(NamedTuple):
    test_totals: str | None
    failure_details: tuple[str, ...]


class StatusReportRequest(NamedTuple):
    run_id: str
    run_dir: Path
    record: RunRecord
    windows: bool


def build_status_document(request: StatusReportRequest) -> dict[str, object]:
    """Machine-readable status document for the AICP bridge and hooks."""
    record = request.record
    module_dir = _module_dir(record)
    runtime_dir = _runtime_dir(request.run_dir, module_dir)
    maven_log = _maven_log(runtime_dir)
    if maven_log is None:
        maven_log = _maven_log(request.run_dir / "evidence" / "loop")
    iteration = _iteration(runtime_dir)
    if iteration is None:
        iteration = _iteration(request.run_dir / "evidence" / "loop")
    summary = (
        extract_maven_failure_summary(
            maven_log.read_text(encoding="utf-8", errors="replace")
        )
        if maven_log is not None
        else MavenFailureSummary(test_totals=None, failure_details=())
    )
    evidence_dir = request.run_dir / "evidence"
    return {
        "runId": record.get("runId", request.run_id),
        "executionId": record.get("executionId"),
        "profileName": record.get("profileName"),
        "status": record.get("status", "UNKNOWN"),
        "reason": record.get("reason"),
        "target": record.get("test"),
        "iteration": iteration,
        "maxIterations": record.get("maxIterations"),
        "changedFiles": list(record.get("changedFiles", ())),
        "branch": record.get("branch"),
        "worktreeRoot": record.get("worktreeRoot"),
        "runDir": str(request.run_dir),
        "evidenceUri": str(evidence_dir),
        "verifier": {
            "testTotals": summary.test_totals,
            "failureDetails": list(summary.failure_details),
            "logPath": str(maven_log) if maven_log is not None else None,
        },
        "submission": dict(record.get("submission", {})),
        "startedAt": record.get("startedAt"),
        "endedAt": record.get("endedAt"),
    }


def _clean_maven_line(line: str) -> str:
    without_ansi = _ANSI_ESCAPE.sub("", line).strip()
    return _MAVEN_PREFIX.sub("", without_ansi).strip()


def extract_maven_failure_summary(output: str) -> MavenFailureSummary:
    test_totals: str | None = None
    details: list[str] = []
    seen: set[str] = set()

    for raw_line in output.splitlines():
        line = _clean_maven_line(raw_line)
        if not line:
            continue

        totals = _TEST_TOTALS.search(line)
        if totals:
            test_totals = totals.group(0)

        is_detail = bool(
            raw_line.lstrip().startswith("[ERROR]")
            or _FAILURE_MARKER.search(line)
            or _TEST_LOCATION.search(line)
            or _EXCEPTION.search(line)
            or _EXPECTED_ACTUAL.search(line)
        )
        if is_detail and line not in seen:
            seen.add(line)
            details.append(line)

    return MavenFailureSummary(
        test_totals=test_totals,
        failure_details=tuple(details[-8:]),
    )


def _module_dir(record: RunRecord) -> Path | None:
    worktree = record.get("worktreeRoot")
    if not worktree:
        return None
    module_rel = record.get("moduleRel") or ""
    return Path(worktree) / module_rel if module_rel else Path(worktree)


def _runtime_dir(run_dir: Path, module_dir: Path | None) -> Path | None:
    candidates: list[Path] = []
    if module_dir is not None:
        candidates.append(module_dir / ".loop")
    candidates.extend(
        (
            run_dir / "evidence" / "submission" / "loop",
            run_dir / "evidence" / "loop",
        )
    )
    return next((path for path in candidates if path.exists()), None)


def _iteration(runtime_dir: Path | None) -> int | None:
    if runtime_dir is None:
        return None
    counter = runtime_dir / "iteration-counter.txt"
    if not counter.exists():
        return None
    value = counter.read_text(encoding="utf-8").strip()
    return int(value) if value.isdigit() else None


def _maven_log(runtime_dir: Path | None) -> Path | None:
    if runtime_dir is None:
        return None
    path = runtime_dir / "maven-output.txt"
    return path if path.exists() else None


def render_status_report(request: StatusReportRequest) -> str:
    record = request.record
    module_dir = _module_dir(record)
    runtime_dir = _runtime_dir(request.run_dir, module_dir)
    maven_log = _maven_log(runtime_dir)
    if maven_log is None:
        maven_log = _maven_log(request.run_dir / "evidence" / "loop")
    iteration = _iteration(runtime_dir)
    if iteration is None:
        iteration = _iteration(request.run_dir / "evidence" / "loop")
    summary = MavenFailureSummary(test_totals=None, failure_details=())
    if maven_log is not None:
        summary = extract_maven_failure_summary(
            maven_log.read_text(encoding="utf-8", errors="replace")
        )

    status = record.get("status", "UNKNOWN")
    # 蔚 2026-11-26 N3：活性提示——死 run 显示活状态无年龄警告（doctor 僵尸阈值
    # 7 天，新鲜尸体读作健康是假阴性）。RUNNING 态给 startedAt 年龄 + 长时未更新警示
    started_at = record.get("startedAt")
    liveness_hint = ""
    if status == "RUNNING" and isinstance(started_at, str) and started_at:
        try:
            started_dt = dt.datetime.fromisoformat(started_at)
            age = dt.datetime.now(dt.timezone.utc) - started_dt.replace(
                tzinfo=started_dt.tzinfo or dt.timezone.utc
            )
            age_hours = age.total_seconds() / 3600
            liveness_hint = f"（已运行 {age_hours:.1f}h）"
            if age_hours > 1:
                liveness_hint += " ⚠ 长时间无终态——可能已死（Ctrl+C/SIGKILL 可绕过回收），交叉核对进程表或 loop doctor"
        except (ValueError, TypeError):
            pass
    lines = [
        f"Run: {record.get('runId', request.run_id)}",
        "",
        f"Status: {status}{liveness_hint}",
        f"Reason: {record.get('reason', '-')}",
        f"Target: {record.get('test', '-')}",
        f"Iteration: {iteration if iteration is not None else '-'} / "
        + str(record.get("maxIterations", "-")),
        "",
        "Last verifier:",
        # 蔚 2026-12-14 单3：占位分两档——ENVIRONMENT 终态根本没跑到 verifier
        # （「输出已捕获」占位与下行「not available」自相矛盾）；跑了但未解析出另说
        f"  {summary.test_totals or ('verifier 未抵达（ENVIRONMENT 终态）' if status.upper() == 'ENVIRONMENT' else '(verifier 跑了但未解析出输出)')}",
    ]
    if status == "FAIL" or summary.failure_details:
        lines.extend(("", "Failure:"))
        if summary.failure_details:
            lines.extend(f"  {detail}" for detail in summary.failure_details)
        else:
            lines.append("  (No structured Maven/JUnit failure details found.)")

    lines.extend(
        (
            "",
            "Full verifier output:",
            f"  {maven_log if maven_log is not None else '(not available)'}",
            "",
            "Evidence:",
            f"  {request.run_dir / 'evidence'}",
        )
    )
    if module_dir is not None and module_dir.exists():
        lines.extend(("", "Enter worktree:"))
        command = "cd /d" if request.windows else "cd"
        lines.append(f'  {command} "{module_dir}"')
    else:
        lines.extend(("", "Worktree: cleaned or unavailable"))

    if maven_log is not None:
        lines.extend(("", "View full log:"))
        command = "type" if request.windows else "less"
        lines.append(f'  {command} "{maven_log}"')
    return "\n".join(lines)
