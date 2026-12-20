"""批量灌入 PostgreSQL 性能实验数据（支持幂等重建与 --clean 清理）。

默认向 tasks 表灌入 60,000 条记录（外加 100 条评论样本），确保：
1. 联合索引 (owner_id, status, id) 对比实验具有足够数据量触发 Seq Scan -> Index Scan；
2. 深分页 OFFSET 50000 LIMIT 20 能完整返回 20 条真实数据；
3. ORM N+1 实验对最新 50 条任务均有关联评论。
"""

import argparse
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from sqlalchemy import delete, func, insert, select

import app.models  # noqa: F401
from app.auth import get_password_hash
from app.database import Base, SessionLocal, engine
from app.models import Comment, Project, Task, User

BENCH_USERNAME = "bench_user"
NOISE_USERS = ("bench_noise_1", "bench_noise_2", "bench_noise_3")
STATUSES = ("TODO", "IN_PROGRESS", "DONE")
PRIORITIES = ("LOW", "MEDIUM", "HIGH")


def clean_benchmark_data(db) -> dict[str, int]:
    """仅清理压测专用账号及其级联数据，绝不误删业务测试数据。"""
    usernames = [BENCH_USERNAME, *NOISE_USERS]
    user_ids = list(
        db.execute(select(User.id).where(User.username.in_(usernames))).scalars().all()
    )
    if not user_ids:
        return {"users": 0, "projects": 0, "tasks": 0, "comments": 0}

    task_ids_subq = select(Task.id).where(Task.owner_id.in_(user_ids))
    del_comments = db.execute(delete(Comment).where(Comment.task_id.in_(task_ids_subq))).rowcount
    del_tasks = db.execute(delete(Task).where(Task.owner_id.in_(user_ids))).rowcount
    del_projects = db.execute(delete(Project).where(Project.owner_id.in_(user_ids))).rowcount
    del_users = db.execute(delete(User).where(User.id.in_(user_ids))).rowcount
    db.commit()
    return {
        "users": del_users,
        "projects": del_projects,
        "tasks": del_tasks,
        "comments": del_comments,
    }


def seed_benchmark_data(
    total_tasks: int = 60_000,
    noise_tasks_per_user: int = 10_000,
    batch_size: int = 5_000,
    reset: bool = True,
) -> dict[str, int | float]:
    """批量灌入压测数据：主压测用户 total_tasks 条 + 多租户干扰数据，模拟真实多用户表分布。"""
    Base.metadata.create_all(bind=engine)
    start = time.perf_counter()

    with SessionLocal() as db:
        if reset:
            clean_benchmark_data(db)

        existing = db.execute(select(User).where(User.username == BENCH_USERNAME)).scalar_one_or_none()
        if existing is not None:
            existing_count = db.execute(
                select(func.count(Task.id)).where(Task.owner_id == existing.id)
            ).scalar_one()
            if existing_count >= total_tasks:
                return {
                    "bench_user_id": existing.id,
                    "bench_tasks": int(existing_count),
                    "total_tasks_in_db": int(db.execute(select(func.count(Task.id))).scalar_one()),
                    "elapsed_seconds": round(time.perf_counter() - start, 3),
                    "skipped": 1,
                }

        hashed_pw = get_password_hash("bench_pass_123")
        bench_user = User(username=BENCH_USERNAME, hashed_password=hashed_pw)
        noise_users = [User(username=u, hashed_password=hashed_pw) for u in NOISE_USERS]
        db.add_all([bench_user, *noise_users])
        db.flush()
        bench_user_id = bench_user.id
        noise_user_ids = [(u.id, u.username) for u in noise_users]

        bench_projects = [
            Project(name=f"Bench Project #{i + 1}", description="Performance benchmark board", owner_id=bench_user_id)
            for i in range(5)
        ]
        noise_projects = [
            Project(name=f"Noise Project {uname}", description="Multi-tenant noise data", owner_id=uid)
            for uid, uname in noise_user_ids
        ]
        db.add_all([*bench_projects, *noise_projects])
        db.flush()

        # 1) 灌入主压测用户的 total_tasks 条任务（使用 Core insert 批量写入，比逐条 ORM add 快一个数量级）
        bench_proj_ids = [p.id for p in bench_projects]
        noise_pairs = [(uid, uname, p.id) for (uid, uname), p in zip(noise_user_ids, noise_projects)]
        inserted = 0
        while inserted < total_tasks:
            chunk = min(batch_size, total_tasks - inserted)
            rows = [
                {
                    "title": f"Benchmark Task #{inserted + i + 1}",
                    "description": f"Synthetic benchmark task payload {inserted + i + 1}",
                    "status": STATUSES[(inserted + i) % 3],
                    "priority": PRIORITIES[(inserted + i) % 3],
                    "project_id": bench_proj_ids[(inserted + i) % len(bench_proj_ids)],
                    "owner_id": bench_user_id,
                }
                for i in range(chunk)
            ]
            db.execute(insert(Task), rows)
            db.commit()
            inserted += chunk

        # 2) 灌入多租户背景任务（让 owner_id 过滤具有真实选择性，避免表里只有单用户导致优化器评估失真）
        for uid, uname, pid in noise_pairs:
            n_done = 0
            while n_done < noise_tasks_per_user:
                chunk = min(batch_size, noise_tasks_per_user - n_done)
                rows = [
                    {
                        "title": f"Noise Task {uname} #{n_done + i + 1}",
                        "description": "Multi-tenant background row",
                        "status": STATUSES[(n_done + i) % 3],
                        "priority": PRIORITIES[(n_done + i) % 3],
                        "project_id": pid,
                        "owner_id": uid,
                    }
                    for i in range(chunk)
                ]
                db.execute(insert(Task), rows)
                db.commit()
                n_done += chunk

        # 3) 为最新 60 条主压测任务各灌入 2 条评论，供 N+1 实验使用
        recent_task_ids = list(
            db.execute(
                select(Task.id)
                .where(Task.owner_id == bench_user_id)
                .order_by(Task.id.desc())
                .limit(60)
            )
            .scalars()
            .all()
        )
        comment_rows = [
            {
                "content": f"Benchmark comment #{c_idx + 1} on task {tid}",
                "task_id": tid,
                "author_id": bench_user_id,
            }
            for tid in recent_task_ids
            for c_idx in range(2)
        ]
        if comment_rows:
            db.execute(insert(Comment), comment_rows)
            db.commit()

        total_in_db = int(db.execute(select(func.count(Task.id))).scalar_one())

    elapsed = round(time.perf_counter() - start, 3)
    return {
        "bench_user_id": bench_user_id,
        "bench_tasks": total_tasks,
        "noise_tasks": noise_tasks_per_user * len(NOISE_USERS),
        "comments": len(comment_rows),
        "total_tasks_in_db": total_in_db,
        "elapsed_seconds": elapsed,
        "skipped": 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="TaskFlow PostgreSQL benchmark data seeder")
    parser.add_argument("--count", type=int, default=60_000, help="Tasks for main bench_user (default: 60000)")
    parser.add_argument("--noise", type=int, default=10_000, help="Noise tasks per tenant user (default: 10000)")
    parser.add_argument("--clean", action="store_true", help="Clean all benchmark data and exit")
    parser.add_argument("--no-reset", action="store_true", help="Reuse existing benchmark data if >= count")
    args = parser.parse_args()

    if args.clean:
        with SessionLocal() as db:
            removed = clean_benchmark_data(db)
        print(f"[CLEANED] {removed}")
        return

    summary = seed_benchmark_data(
        total_tasks=args.count,
        noise_tasks_per_user=args.noise,
        reset=not args.no_reset,
    )
    print(f"[SEEDED] {summary}")


if __name__ == "__main__":
    main()
