"""看板统计 Redis Cache-Aside 缓存服务（含精准失效与宕机优雅降级）。

核心模式（Cache-Aside 旁路缓存）：
- 读：先查 Redis -> 命中直接返回；未命中查 DB 聚合后回填 Redis（带 TTL）。
- 写：先更新 DB，再删除受影响的缓存 Key（避免并发写覆盖脏数据）。
- 容错：任何 Redis 断连/超时异常均被捕获降级为直查 DB，绝不拖垮主业务。
"""

import json
import logging
from typing import Any

import redis
from redis.exceptions import RedisError

from app.config import settings

logger = logging.getLogger(__name__)

STATS_CACHE_TTL_SECONDS = 60

_redis_client: redis.Redis | None = None


def get_redis_client() -> redis.Redis:
    """懒加载 Redis 连接池客户端（短超时配置，防止 Redis 宕机阻塞接口）。"""
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
        )
    return _redis_client


def set_redis_client(client: redis.Redis | None) -> None:
    """允许测试或运维注入/重置 Redis 客户端（用于模拟宕机降级测试）。"""
    global _redis_client
    _redis_client = client


def _stats_key(owner_id: int, project_id: int | None = None) -> str:
    if project_id is None:
        return f"taskflow:stats:user:{owner_id}:all"
    return f"taskflow:stats:user:{owner_id}:project:{project_id}"


def get_cached_stats(owner_id: int, project_id: int | None = None) -> dict[str, Any] | None:
    """读取看板统计缓存；Redis 不可用或解析异常时静默降级返回 None。"""
    key = _stats_key(owner_id, project_id)
    try:
        raw = get_redis_client().get(key)
        if raw is None:
            return None
        return json.loads(raw)
    except (RedisError, OSError, ValueError) as exc:
        logger.warning("Redis read failed for %s, degrading to DB: %s", key, exc)
        return None


def set_cached_stats(
    owner_id: int,
    stats_payload: dict[str, Any],
    project_id: int | None = None,
    ttl_seconds: int = STATS_CACHE_TTL_SECONDS,
) -> bool:
    """回填看板统计缓存并设置 TTL；Redis 不可用时忽略不报错。"""
    key = _stats_key(owner_id, project_id)
    try:
        get_redis_client().setex(key, ttl_seconds, json.dumps(stats_payload, ensure_ascii=False))
        return True
    except (RedisError, OSError) as exc:
        logger.warning("Redis write failed for %s, continuing without cache: %s", key, exc)
        return False


def invalidate_stats_cache(owner_id: int, project_id: int | None = None) -> None:
    """任务/项目发生变更时，精准删除用户总看板与对应项目的统计缓存。"""
    keys = [_stats_key(owner_id, None)]
    if project_id is not None:
        keys.append(_stats_key(owner_id, project_id))
    try:
        get_redis_client().delete(*keys)
    except (RedisError, OSError) as exc:
        logger.warning("Redis invalidate failed for %s: %s", keys, exc)


def compute_board_stats_with_cache(
    db,
    owner_id: int,
    project_id: int | None = None,
) -> dict[str, Any]:
    """看板统计 Cache-Aside 全链路：先查 Redis，未命中则走 SQL GROUP BY 聚合再回填缓存。"""
    from sqlalchemy import func, select
    from app.models import Task

    cached = get_cached_stats(owner_id, project_id)
    if cached is not None:
        return {**cached, "source": "cache"}

    base_filter = [Task.owner_id == owner_id]
    if project_id is not None:
        base_filter.append(Task.project_id == project_id)

    status_rows = db.execute(
        select(Task.status, func.count(Task.id))
        .where(*base_filter)
        .group_by(Task.status)
    ).all()
    priority_rows = db.execute(
        select(Task.priority, func.count(Task.id))
        .where(*base_filter)
        .group_by(Task.priority)
    ).all()

    status_counts = {"TODO": 0, "IN_PROGRESS": 0, "DONE": 0}
    for st, cnt in status_rows:
        status_counts[st] = int(cnt)

    priority_counts = {"LOW": 0, "MEDIUM": 0, "HIGH": 0}
    for prio, cnt in priority_rows:
        priority_counts[prio] = int(cnt)

    payload = {
        "project_id": project_id,
        "total": sum(status_counts.values()),
        "todo": status_counts["TODO"],
        "in_progress": status_counts["IN_PROGRESS"],
        "done": status_counts["DONE"],
        "by_priority": priority_counts,
    }
    set_cached_stats(owner_id, payload, project_id=project_id)
    return {**payload, "source": "db"}
