from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

from cli_parser import CliArguments, CliHandlers, build_parser
from config_commands import (
    add_agent_argument,
    clear_agent,
    clear_agent_arguments,
    clear_delivery,
    clear_hook_on_complete,
    clear_runtime_root,
    configure_agent,
    configure_commit_template,
    configure_hook_on_complete,
    configure_review_command,
    configure_runtime_root,
    show_config,
)
from iteration_runner import run_iteration_cli
from run_controller import execute_run
from run_preparation import RunOptions
from run_store import load_run_record, write_run_record
from run_environment import RunEnvironmentError
from runtime_store import (
    RunNotFoundError,
    find_run_dir_on_disk,
    find_stale_run_dirs,
    find_zombie_runs,
    list_run_index,
    mark_zombie_runs,
    prune_run_index,
    prune_stale_run_dirs,
)
from loop_doctor import fix_venv_tools, render_doctor, run_doctor
from status_report import (
    StatusReportRequest,
    build_status_document,
    render_status_report,
)
from submission_preflight import SubmitOptions
from submission_runner import submit_run
from worktree_lifecycle import (
    CleanupRequest,
    WorktreeCleanupError,
    cleanup_worktree,
)

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
PROFILES_DIR = ROOT_DIR / "profiles"


def eprint(message: str) -> None:
    # 蔚 2026-11-19 P3-1：重定向到文件时 stdout 块缓冲、stderr 无缓冲——ERROR 行会
    # 插队到尚未刷出的 header 之前（排障误导）。先刷 stdout 再打 stderr，保时序。
    sys.stdout.flush()
    print(message, file=sys.stderr, flush=True)


def local_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).astimezone()


def _local_short(iso: str | None) -> str:
    """蔚 2026-12-08 单4：UTC ISO → 本地 YYYY-MM-DD HH:MM——此前 status --list
    的 CREATED 用 [:19] 切掉 +00:00，列表看似本地实为 UTC（与 --json 的
    endedAt 本地 +08:00 差 8h 割裂）。--json 保留原始串不动。"""
    if not iso:
        return "?"
    try:
        parsed = dt.datetime.fromisoformat(str(iso))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone().strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return str(iso)


def cmd_run(args: CliArguments) -> int:
    known_profiles = (
        sorted(entry.name for entry in PROFILES_DIR.iterdir() if (entry / "profile.json").is_file())
        if PROFILES_DIR.is_dir()
        else []
    )
    if args.profile not in known_profiles:
        eprint(f"[loop] ERROR: Unknown profile: {args.profile}")
        eprint(
            "        Available: "
            + (", ".join(known_profiles) if known_profiles else f"(none found under {PROFILES_DIR})")
        )
        return 1
    if not (args.test or args.target):
        eprint("[loop] ERROR: one of --test / --target is required")
        eprint("        e.g. loop run java-ut-fixer --test com.example.FooTest")
        return 1
    return execute_run(
        RunOptions(
            args.profile,
            args.target or args.test,
            args.max_iterations,
            args.agent_command,
            args.agent_protocol,
            args.agent_arg,
            args.maven,
            args.require_clean,
            Path.cwd().resolve(),
            PROFILES_DIR,
            SCRIPT_DIR / "loop_cli.py",
            sys.executable,
            args.execution_id,
        )
    )


def cmd_status(args: CliArguments) -> int:
    if args.list_runs:
        # 蔚 2026-12-20 单3：--limit 0 语义定死（显式无上限）——此前 or 20 的
        # falsy 惯用法把 0 静默改写成默认 20；改 None-aware 默认
        # 蔚 2026-12-20 单1【P2】：--json 透传——help 承诺 machine-readable 但
        # list 路径曾静默无视（机器消费者零警告拿到人读表格）
        effective_limit = args.limit if args.limit is not None else 20
        return print_run_list(
            limit=effective_limit, status_filter=args.status_filter or None, as_json=args.json
        )
    # 蔚 2026-12-14 单1【P2】：无参裸调守卫——help 写「Omit with --list to browse
    # runs」但守卫缺位：run_id=None 直穿 load_run_record → locate_run 拼
    # PosixPath/None → 裸堆栈 TypeError。友好引导 + 非零退出（不裸奔堆栈）。
    if args.run_id is None:
        eprint("[loop] ERROR: status 需要 run_id（既无 run_id 也无 --list）")
        eprint("        用法：loop status <run_id> | loop status --list [--limit N]")
        return 2
    try:
        run_dir, meta = load_run_record(args.run_id)
    except RunNotFoundError:
        # 蔚 2026-11-11 P2：索引未命中 ≠ 不存在——gc 治理出索引的现场仍在磁盘上，
        # 「保留现场」不该变成查询黑洞。扫 runs/ 兜底展示。
        disk_dir = find_run_dir_on_disk(args.run_id)
        if disk_dir is None:
            eprint(f"[loop] ERROR: Run not found: {args.run_id}")
            eprint("        Use 'loop status --list' to see available runs.")
            return 1
        try:
            document = json.loads((disk_dir / "run.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            document = {}
        print(f"[loop] status: {args.run_id} 已出索引（gc 治理），现场保留在 {disk_dir}")
        print(f"  status: {document.get('status', 'unknown')} · startedAt: {document.get('startedAt', '?')}")
        if document.get("abandonedAt"):
            print(f"  abandonedAt: {document['abandonedAt']}")
        return 0
    request = StatusReportRequest(args.run_id, run_dir, meta, os.name == "nt")
    if args.json:
        print(json.dumps(build_status_document(request), ensure_ascii=False, indent=2))
        return 0
    print(render_status_report(request))
    return 0


def print_run_list(
    limit: int = 20, status_filter: str | None = None, as_json: bool = False
) -> int:
    # 蔚 2026-12-20 单2：负值拒绝——entries[:负数] 是 Python 负切片静默取前
    # N-|limit| 条 + 尾行打胡话（showing -5 of 25），语义与字面双错；与
    # 12-14 裸调守卫同口径（友好引导 + 非零退出）
    if limit < 0:
        eprint(f"[loop] ERROR: --limit 不能为负（收到 {limit}）——负切片语义错，请给 0（无上限）或正整数")
        return 2
    entries = sorted(
        list_run_index().items(),
        key=lambda item: item[1].created_at,
        reverse=True,
    )
    if status_filter:
        wanted = status_filter.lower()
        entries = [item for item in entries if item[1].status == wanted]
    # 蔚 2026-12-14 单2：截断声明——索引跨 21 条界后默认 20 条静默截断（最老
    # pass run 隐身）；超限打尾行 + --limit 旗标。过滤先于截断的顺序不动。
    total = len(entries)
    # 蔚 2026-12-20 单3：--limit 0 = 显式无上限（此前 or 20 的 falsy 惯用法
    # 静默改写 + [:0] 空切片陷阱——语义定死：0 展示全部）
    if limit == 0:
        limit = total
    entries = entries[:limit]
    if not entries:
        if as_json:
            print(
                json.dumps(
                    {"runs": [], "total": total, "limit": limit, "omitted": 0},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        print("[loop] no matching runs in the index")
        return 0
    if as_json:
        # 蔚 2026-12-20 单1【P2】：list 的机器面——runs 数组 + total/limit/
        # omitted 结构化字段：截断信息从人读尾行升级为机器字段，AICP bridge
        # 可分页决策（created_at 原始 ISO——人读面才有 _local_short）
        payload = {
            "runs": [
                {
                    "run_id": run_id,
                    "status": entry.status,
                    "created_at": entry.created_at,
                    "path": entry.path,
                }
                for run_id, entry in entries
            ],
            "total": total,
            "limit": limit,
            "omitted": max(0, total - len(entries)),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    # 蔚 2026-12-02 单3：STATUS 列宽自适应——environment(11)/interrupted(11)/
    # failed:abandoned(16) 等新终态此前被 <10+[:9] 截成 environme；按当前最长终态计算
    status_w = max([10] + [len(entry.status) for _, entry in entries]) if entries else 10
    print(f"{'RUN ID':<40} {'STATUS':<{status_w}} {'CREATED':<20} PATH")
    for run_id, entry in entries:
        # 1970 epoch 兜底只影响人读表格；--json 保持机器契约不变
        # 蔚 2026-12-08 单4：CREATED 本地短格式（YYYY-MM-DD HH:MM）——此前
        # [:19] 切掉 +00:00，列表看似本地实为 UTC（与 --json endedAt 差 8h）
        created = _local_short(entry.created_at)
        if entry.created_at.startswith("1970"):
            created = "<mtime-unknown>"
        print(f"{run_id[:39]:<40} {entry.status:<{status_w}} {created:<20} {entry.path}")
    if total > limit:
        print(f"(showing {limit} of {total} —— --status 过滤 / gc --prune 收敛，或 --limit N 扩容)")

    return 0


def cmd_cleanup(args: CliArguments) -> int:
    try:
        run_dir, meta = load_run_record(args.run_id)
    except RunNotFoundError:
        eprint(f"[loop] ERROR: Run not found: {args.run_id}")
        eprint("        Use 'loop status --list' to see available runs.")
        return 1
    repo_root = Path(meta["repoRoot"])
    wt_root = Path(meta["worktreeRoot"])
    branch = meta.get("branch")

    worktree_present = wt_root.exists()
    if worktree_present:
        print(f"[loop] removing worktree: {wt_root}")
    else:
        print("[loop] worktree already absent")

    if args.delete_branch and branch:
        print(f"[loop] deleting branch: {branch}")
    outcome = cleanup_worktree(
        CleanupRequest(
            repo_root,
            wt_root,
            meta.get("baselineRef"),
            branch,
            args.delete_branch,
        )
    )
    if not outcome.success:
        raise WorktreeCleanupError(outcome, meta.get("baselineRef"))
    meta["cleanedAt"] = local_now().isoformat(timespec="seconds")
    write_run_record(run_dir, meta)
    print(f"[loop] evidence preserved: {run_dir / 'evidence'}")
    return 0


def cmd_submit(args: CliArguments) -> int:
    return submit_run(
        SubmitOptions(
            args.run_id,
            args.yes,
            args.message,
            args.message_file,
            args.commit_template,
            args.review_command,
            args.no_review,
            args.keep_worktree,
        )
    )


def cmd_config_commit_template(args: CliArguments) -> int:
    return configure_commit_template(args.path)


def cmd_config_review_command(args: CliArguments) -> int:
    return configure_review_command(args.command)


def cmd_config_clear_delivery(_args: CliArguments) -> int:
    return clear_delivery()


def cmd_config_agent(args: CliArguments) -> int:
    return configure_agent(args.command, args.protocol)


def cmd_config_agent_arg(args: CliArguments) -> int:
    return add_agent_argument(args.value)


def cmd_config_clear_agent_args(_args: CliArguments) -> int:
    return clear_agent_arguments()


def cmd_config_runtime_root(args: CliArguments) -> int:
    return configure_runtime_root(args.path)


def cmd_config_clear_runtime_root(_args: CliArguments) -> int:
    return clear_runtime_root()


def cmd_config_show(_args: CliArguments) -> int:
    return show_config()


def cmd_config_clear_agent(_args: CliArguments) -> int:
    return clear_agent()


def cmd_config_hook_on_complete(args: CliArguments) -> int:
    return configure_hook_on_complete(args.url)


def cmd_config_clear_hook_on_complete(_args: CliArguments) -> int:
    return clear_hook_on_complete()


def parse_max_age(value: str) -> int:
    text = str(value or "").strip().lower()
    if text.endswith("d"):
        text = text[:-1]
    days = int(text) if text.isdigit() else 0
    if days < 1:
        raise ValueError("--max-age 需为正整数天数，支持 Nd 后缀或纯数字（如 7d 或 30）")
    return days


def cmd_gc(args: CliArguments) -> int:
    dry_run = args.dry_run or not args.prune
    # 蔚 11-03 工单#1：僵尸 RUNNING 治理——报告模式列出，--prune 转 failed:abandoned
    zombies = find_zombie_runs()
    for run_id, started, _path in zombies:
        verb = "zombie→failed:abandoned" if not dry_run else "zombie（--prune 转 failed:abandoned）"
        print(f"[loop] gc: {verb} {run_id} (started {started})")
    if zombies and not dry_run:
        mark_zombie_runs()
    removed = prune_run_index(dry_run=dry_run, max_age_days=parse_max_age(args.max_age))
    # 蔚 2026-11-11 P2：磁盘级兜底——出索引的孤儿现场清理通道（报告先行）
    stale = find_stale_run_dirs(parse_max_age(args.max_age))
    if stale:
        print(f"[loop] gc: 磁盘现场报告（出索引孤儿，--max-age {args.max_age}）")
        for run_id, status, age, path in stale:
            verb = "已删现场" if not dry_run else "将删（--prune 执行）"
            print(f"  {run_id} · {status} · {age} 天 · {path} → {verb}")
        if not dry_run:
            prune_stale_run_dirs(parse_max_age(args.max_age))
    if not removed and not zombies and not stale:
        print("[loop] gc: nothing to prune")
        return 0
    verb = "would prune" if dry_run else "pruned"
    for run_id, status, path in removed:
        print(f"[loop] gc: {verb} {run_id} (status={status}) {path}")
    return 0


def cmd_doctor(args: CliArguments) -> int:
    if args.fix:
        print(f"[loop] doctor --fix: {fix_venv_tools(ROOT_DIR)}")
    report, failures = render_doctor(run_doctor(ROOT_DIR))
    print(report)
    warns = sum(1 for line in report.splitlines() if "⚠" in line)
    strict = args.strict or bool(os.environ.get("LOOP_DOCTOR_STRICT"))
    if strict and (failures or warns):
        eprint(f"[loop] doctor --strict: 存在 ✗/{fails_hint(warns)}，环境未就绪")
        return 1
    if failures:
        eprint("[loop] doctor: 存在必须修复项（✗），见上方 fix 提示")
        return 1
    return 0


def fails_hint(warns: int) -> str:
    return f"⚠×{warns}" if warns else "✗"


def cli_handlers() -> CliHandlers:
    return CliHandlers(
        run=cmd_run,
        submit=cmd_submit,
        config_agent=cmd_config_agent,
        config_agent_arg=cmd_config_agent_arg,
        config_clear_agent_args=cmd_config_clear_agent_args,
        config_commit_template=cmd_config_commit_template,
        config_review_command=cmd_config_review_command,
        config_clear_delivery=cmd_config_clear_delivery,
        config_runtime_root=cmd_config_runtime_root,
        config_clear_runtime_root=cmd_config_clear_runtime_root,
        config_show=cmd_config_show,
        config_clear_agent=cmd_config_clear_agent,
        config_hook_on_complete=cmd_config_hook_on_complete,
        config_clear_hook_on_complete=cmd_config_clear_hook_on_complete,
        status=cmd_status,
        cleanup=cmd_cleanup,
        gc=cmd_gc,
        doctor=cmd_doctor,
    )


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "_iteration":
        return run_iteration_cli(argv[1:])
    # 蔚 2026-12-02 顺手：help 裸词给 -h 等价体验——新手第一输入不该吃 invalid choice
    if argv and argv[0] == "help":
        argv = ["-h"]

    parser = build_parser(cli_handlers())
    args = parser.parse_args(argv, namespace=CliArguments())
    try:
        return args.func(args)
    except KeyboardInterrupt:
        eprint("\n[loop] interrupted")
        return 130
    except RunNotFoundError as exc:
        eprint(f"[loop] ERROR: {exc}")
        eprint("        Use 'loop status --list' to see available runs.")
        return 1
    except RunEnvironmentError as exc:
        # 蔚 2026-11-19 P3-2：运行环境类错误退出码对齐 1——此前落进宽捕获 return 2，
        # 与 argparse 用法错误撞码（规范：环境错 1 / 用法错 2）
        eprint(f"[loop] ERROR: {exc}")
        return 1
    except (OSError, UnicodeError, RuntimeError, ValueError) as exc:
        eprint(f"[loop] ERROR: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
