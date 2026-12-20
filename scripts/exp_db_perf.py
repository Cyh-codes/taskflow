"""TaskFlow PostgreSQL 16 三大性能对比实证实验脚本。

真实运行并记录以下 3 组对比原始输出（严禁编造）：
  实验 A：无联合索引 vs B-Tree 联合索引 (owner_id, status, id) 的 EXPLAIN (ANALYZE, BUFFERS) 与耗时对比
  实验 B：深分页 OFFSET 50000 LIMIT 20 vs 游标分页 WHERE owner_id=:uid AND id < :cursor ORDER BY id DESC LIMIT 20
  实验 C：SQLAlchemy before_cursor_execute 事件监听统计：懒加载评论 (1+N 条 SQL) vs selectinload (2 条 SQL)
"""

import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from sqlalchemy import event, select, text
from sqlalchemy.orm import selectinload

from app.database import SessionLocal, engine
from app.models import Task, User
from scripts.seed_benchmark_data import BENCH_USERNAME, seed_benchmark_data

INDEX_NAME = "idx_tasks_owner_status_id"


def _run_explain(conn, sql: str, params: dict[str, Any]) -> list[str]:
    rows = conn.execute(text(f"EXPLAIN (ANALYZE, BUFFERS) {sql}"), params).scalars().all()
    return list(rows)


def _extract_exec_ms(plan_lines: list[str]) -> float | None:
    for line in plan_lines:
        if line.strip().startswith("Execution Time:"):
            # e.g. "Execution Time: 12.345 ms"
            parts = line.strip().split()
            try:
                return float(parts[2])
            except (IndexError, ValueError):
                return None
    return None


def _time_query_rounds(conn, sql: str, params: dict[str, Any], rounds: int = 15) -> dict[str, Any]:
    stmt = text(sql)
    # 预热 2 轮减少冷缓冲抖动
    for _ in range(2):
        conn.execute(stmt, params).fetchall()

    latencies_ms: list[float] = []
    row_count = 0
    for _ in range(rounds):
        t0 = time.perf_counter()
        rows = conn.execute(stmt, params).fetchall()
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        row_count = len(rows)

    return {
        "rounds": rounds,
        "rows_returned": row_count,
        "median_ms": round(statistics.median(latencies_ms), 3),
        "mean_ms": round(statistics.mean(latencies_ms), 3),
        "min_ms": round(min(latencies_ms), 3),
        "max_ms": round(max(latencies_ms), 3),
    }


def experiment_a_composite_index(bench_user_id: int, rounds: int = 15) -> dict[str, Any]:
    """实验 A：无联合索引 vs 创建 (owner_id, status, id) 联合索引前后对比。

    同时对比两种看板高频查询：
      - A1 列表排序查询 (ORDER BY id DESC LIMIT 20)：消除主键逆扫丢弃 3 万+ 行，直走联合索引定位
      - A2 状态统计查询 (COUNT(*) WHERE owner_id=? AND status=?)：触发 Seq Scan -> Index Only Scan（覆盖索引）
    """
    list_sql = (
        "SELECT id, title, status, priority "
        "FROM tasks "
        "WHERE owner_id = :uid AND status = :status "
        "ORDER BY id DESC "
        "LIMIT 20"
    )
    count_sql = (
        "SELECT COUNT(*) "
        "FROM tasks "
        "WHERE owner_id = :uid AND status = :status"
    )
    params = {"uid": bench_user_id, "status": "TODO"}

    with engine.begin() as conn:
        conn.execute(text(f"DROP INDEX IF EXISTS {INDEX_NAME}"))
        conn.execute(text("ANALYZE tasks"))

    with engine.connect() as conn:
        plan_list_without = _run_explain(conn, list_sql, params)
        timing_list_without = _time_query_rounds(conn, list_sql, params, rounds=rounds)
        plan_count_without = _run_explain(conn, count_sql, params)
        timing_count_without = _time_query_rounds(conn, count_sql, params, rounds=rounds)

    with engine.begin() as conn:
        conn.execute(text(f"CREATE INDEX {INDEX_NAME} ON tasks (owner_id, status, id)"))
        conn.execute(text("ANALYZE tasks"))

    with engine.connect() as conn:
        # 预热一次使 VISIBILITY MAP / 缓冲区生效
        conn.execute(text(count_sql), params).fetchall()
        plan_list_with = _run_explain(conn, list_sql, params)
        timing_list_with = _time_query_rounds(conn, list_sql, params, rounds=rounds)
        plan_count_with = _run_explain(conn, count_sql, params)
        timing_count_with = _time_query_rounds(conn, count_sql, params, rounds=rounds)

    speedup_list = round(timing_list_without["median_ms"] / max(timing_list_with["median_ms"], 0.001), 2)
    speedup_count = round(timing_count_without["median_ms"] / max(timing_count_with["median_ms"], 0.001), 2)
    return {
        "index_ddl": f"CREATE INDEX {INDEX_NAME} ON tasks (owner_id, status, id)",
        "list_query": {
            "sql": list_sql,
            "without_index": {
                "explain": plan_list_without,
                "explain_execution_ms": _extract_exec_ms(plan_list_without),
                "timing": timing_list_without,
            },
            "with_index": {
                "explain": plan_list_with,
                "explain_execution_ms": _extract_exec_ms(plan_list_with),
                "timing": timing_list_with,
            },
            "speedup_median_x": speedup_list,
        },
        "count_query": {
            "sql": count_sql,
            "without_index": {
                "explain": plan_count_without,
                "explain_execution_ms": _extract_exec_ms(plan_count_without),
                "timing": timing_count_without,
            },
            "with_index": {
                "explain": plan_count_with,
                "explain_execution_ms": _extract_exec_ms(plan_count_with),
                "timing": timing_count_with,
            },
            "speedup_median_x": speedup_count,
        },
    }


def experiment_b_deep_vs_cursor_pagination(bench_user_id: int, rounds: int = 15) -> dict[str, Any]:
    """实验 B：深分页 OFFSET 50000 LIMIT 20 vs 游标分页 WHERE owner_id=:uid AND id < :cursor LIMIT 20。"""
    with engine.connect() as conn:
        # 查出第 50,000 条记录的 ID 作为等价游标位置，保证两组查询命中的数据窗口完全一致
        cursor_row = conn.execute(
            text(
                "SELECT id FROM tasks "
                "WHERE owner_id = :uid "
                "ORDER BY id DESC "
                "OFFSET 49999 LIMIT 1"
            ),
            {"uid": bench_user_id},
        ).scalar_one()

        offset_sql = (
            "SELECT id, title, status, priority "
            "FROM tasks "
            "WHERE owner_id = :uid "
            "ORDER BY id DESC "
            "OFFSET 50000 LIMIT 20"
        )
        cursor_sql = (
            "SELECT id, title, status, priority "
            "FROM tasks "
            "WHERE owner_id = :uid AND id < :cursor_id "
            "ORDER BY id DESC "
            "LIMIT 20"
        )
        offset_params = {"uid": bench_user_id}
        cursor_params = {"uid": bench_user_id, "cursor_id": int(cursor_row)}

        # 确保 (owner_id, id) 辅助定位存在或观察真实主键/联合索引效果；注意 idx_tasks_owner_status_id 含 status，
        # 若要支撑纯 owner_id + id 游标分页，先对比现有索引，再记录 (owner_id, id) 是否参与。
        plan_offset = _run_explain(conn, offset_sql, offset_params)
        timing_offset = _time_query_rounds(conn, offset_sql, offset_params, rounds=rounds)

        plan_cursor = _run_explain(conn, cursor_sql, cursor_params)
        timing_cursor = _time_query_rounds(conn, cursor_sql, cursor_params, rounds=rounds)

    speedup_median = round(timing_offset["median_ms"] / max(timing_cursor["median_ms"], 0.001), 2)
    return {
        "cursor_id": int(cursor_row),
        "offset_pagination": {
            "sql": offset_sql,
            "explain": plan_offset,
            "explain_execution_ms": _extract_exec_ms(plan_offset),
            "timing": timing_offset,
        },
        "cursor_pagination": {
            "sql": cursor_sql,
            "explain": plan_cursor,
            "explain_execution_ms": _extract_exec_ms(plan_cursor),
            "timing": timing_cursor,
        },
        "speedup_median_x": speedup_median,
    }


def experiment_c_orm_n_plus_one(bench_user_id: int, sample_tasks: int = 50) -> dict[str, Any]:
    """实验 C：SQLAlchemy 事件监听统计 懒加载 N+1 (1+N SQL) vs selectinload (2 SQL)。"""
    sql_log: list[str] = []

    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        sql_log.append(statement)

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        # 1) 懒加载模式（默认）：先查 50 条 Task，再循环访问 task.comments 触发 N 条子查询
        sql_log.clear()
        t0 = time.perf_counter()
        with SessionLocal() as db:
            tasks = list(
                db.execute(
                    select(Task)
                    .where(Task.owner_id == bench_user_id)
                    .order_by(Task.id.desc())
                    .limit(sample_tasks)
                )
                .scalars()
                .all()
            )
            lazy_comment_total = sum(len(t.comments) for t in tasks)
        lazy_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        lazy_sql_count = len(sql_log)

        # 2) selectinload 预加载模式：1 条查 Task + 1 条 WHERE task_id IN (...) 批量拉评论
        sql_log.clear()
        t1 = time.perf_counter()
        with SessionLocal() as db:
            tasks_eager = list(
                db.execute(
                    select(Task)
                    .options(selectinload(Task.comments))
                    .where(Task.owner_id == bench_user_id)
                    .order_by(Task.id.desc())
                    .limit(sample_tasks)
                )
                .scalars()
                .all()
            )
            eager_comment_total = sum(len(t.comments) for t in tasks_eager)
        eager_ms = round((time.perf_counter() - t1) * 1000.0, 3)
        eager_sql_count = len(sql_log)
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)

    return {
        "sample_tasks": sample_tasks,
        "lazy_load": {
            "sql_count": lazy_sql_count,
            "comments_loaded": lazy_comment_total,
            "elapsed_ms": lazy_ms,
        },
        "selectinload": {
            "sql_count": eager_sql_count,
            "comments_loaded": eager_comment_total,
            "elapsed_ms": eager_ms,
        },
        "sql_reduction": f"{lazy_sql_count} -> {eager_sql_count}",
        "speedup_x": round(lazy_ms / max(eager_ms, 0.001), 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run PostgreSQL 16 performance comparison experiments")
    parser.add_argument("--rounds", type=int, default=15, help="Timing rounds per SQL query (default: 15)")
    parser.add_argument("--ensure-seed", action="store_true", help="Seed benchmark data if not present")
    parser.add_argument("--json-out", type=str, default="", help="Optional path to save raw JSON results")
    args = parser.parse_args()

    if args.ensure_seed:
        seed_info = seed_benchmark_data(reset=False)
        print(f"[SEED CHECK] {seed_info}")

    with SessionLocal() as db:
        bench_user = db.execute(select(User).where(User.username == BENCH_USERNAME)).scalar_one_or_none()
        if bench_user is None:
            raise SystemExit("Benchmark user not found. Run `python scripts/seed_benchmark_data.py` first.")
        bench_user_id = bench_user.id
        total_rows = db.execute(text("SELECT COUNT(*) FROM tasks")).scalar_one()
        bench_rows = db.execute(
            text("SELECT COUNT(*) FROM tasks WHERE owner_id = :uid"),
            {"uid": bench_user_id},
        ).scalar_one()

    print("=" * 72)
    print(f"TaskFlow PostgreSQL 16 性能对比实验 | tasks 总行数={total_rows:,} | bench_user 行数={bench_rows:,}")
    print("=" * 72)

    exp_a = experiment_a_composite_index(bench_user_id, rounds=args.rounds)
    print("\n--- [实验 A1] 无联合索引 vs (owner_id, status, id) 联合索引 (列表排序 LIMIT 20) ---")
    print("▶ 无索引 EXPLAIN (ANALYZE, BUFFERS):")
    print("\n".join("  " + l for l in exp_a["list_query"]["without_index"]["explain"]))
    print(f"  多轮耗时: {exp_a['list_query']['without_index']['timing']}")
    print("▶ 有联合索引 EXPLAIN (ANALYZE, BUFFERS):")
    print("\n".join("  " + l for l in exp_a["list_query"]["with_index"]["explain"]))
    print(f"  多轮耗时: {exp_a['list_query']['with_index']['timing']}")
    print(f"  => 中位数提速: {exp_a['list_query']['speedup_median_x']}x")

    print("\n--- [实验 A2] 无联合索引 vs 联合索引 (状态统计 COUNT(*): Seq Scan -> Index Only Scan) ---")
    print("▶ 无索引 EXPLAIN (ANALYZE, BUFFERS):")
    print("\n".join("  " + l for l in exp_a["count_query"]["without_index"]["explain"]))
    print(f"  多轮耗时: {exp_a['count_query']['without_index']['timing']}")
    print("▶ 有联合索引 EXPLAIN (ANALYZE, BUFFERS):")
    print("\n".join("  " + l for l in exp_a["count_query"]["with_index"]["explain"]))
    print(f"  多轮耗时: {exp_a['count_query']['with_index']['timing']}")
    print(f"  => 中位数提速: {exp_a['count_query']['speedup_median_x']}x")

    exp_b = experiment_b_deep_vs_cursor_pagination(bench_user_id, rounds=args.rounds)
    print("\n--- [实验 B] 深分页 OFFSET 50000 LIMIT 20 vs 游标分页 ---")
    print("▶ OFFSET 50000 EXPLAIN (ANALYZE, BUFFERS):")
    print("\n".join("  " + l for l in exp_b["offset_pagination"]["explain"]))
    print(f"  多轮耗时: {exp_b['offset_pagination']['timing']}")
    print(f"▶ 游标分页 (id < {exp_b['cursor_id']}) EXPLAIN (ANALYZE, BUFFERS):")
    print("\n".join("  " + l for l in exp_b["cursor_pagination"]["explain"]))
    print(f"  多轮耗时: {exp_b['cursor_pagination']['timing']}")
    print(f"  => 中位数提速: {exp_b['speedup_median_x']}x")

    exp_c = experiment_c_orm_n_plus_one(bench_user_id, sample_tasks=50)
    print("\n--- [实验 C] ORM 懒加载 N+1 vs selectinload 预加载 (50 Tasks) ---")
    print(f"  懒加载      : SQL 次数={exp_c['lazy_load']['sql_count']} | 评论数={exp_c['lazy_load']['comments_loaded']} | 耗时={exp_c['lazy_load']['elapsed_ms']} ms")
    print(f"  selectinload: SQL 次数={exp_c['selectinload']['sql_count']} | 评论数={exp_c['selectinload']['comments_loaded']} | 耗时={exp_c['selectinload']['elapsed_ms']} ms")
    print(f"  => SQL 压缩: {exp_c['sql_reduction']} | 耗时提速: {exp_c['speedup_x']}x")

    report = {
        "total_tasks_in_db": int(total_rows),
        "bench_user_tasks": int(bench_rows),
        "experiment_a_composite_index": exp_a,
        "experiment_b_pagination": exp_b,
        "experiment_c_n_plus_one": exp_c,
    }
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n[SAVED] Raw JSON report written to {args.json_out}")


if __name__ == "__main__":
    main()
