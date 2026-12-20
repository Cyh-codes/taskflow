"""基于 Redis SET NX EX 的写接口幂等性保护（Idempotency-Key 防重复创建）。

核心原理（面试高频考点）：
- 客户端在 POST /api/tasks 携带可选请求头 Idempotency-Key（按 owner_id 隔离防跨用户串键）；
- 通过 Redis 原子命令 `SET key {"status":"processing"} NX EX 30` 抢占执行权：
  1. 抢占成功 -> 执行真实入库，成功后回写 `{"status":"done","data":...}`（TTL 300s），异常时删除占位键；
  2. 抢占失败 -> 读取已有状态：若已完成则直接回放首次创建的响应（不重复写库），若仍在处理中则返回 409 Conflict；
- Redis 宕机时平滑降级直通 DB，不阻塞主链路。
"""

import json
import logging
from typing import Any

from fastapi import HTTPException, status
from redis.exceptions import RedisError

from app.services.cache import get_redis_client

logger = logging.getLogger(__name__)

IDEMPOTENCY_LOCK_TTL_SECONDS = 30
IDEMPOTENCY_RESULT_TTL_SECONDS = 300


def _idem_key(owner_id: int, idempotency_key: str) -> str:
    return f"taskflow:idem:user:{owner_id}:{idempotency_key.strip()}"


def begin_idempotent_request(owner_id: int, idempotency_key: str) -> dict[str, Any] | None:
    """尝试抢占幂等键：
    - 返回 None 表示首次请求已抢占成功，调用方应继续写库；
    - 返回 dict 表示命中已完成的幂等结果，调用方直接回放；
    - 若同一请求仍在并发执行中，抛出 409 Conflict。
    """
    key = _idem_key(owner_id, idempotency_key)
    try:
        client = get_redis_client()
        acquired = client.set(
            key,
            json.dumps({"status": "processing"}),
            nx=True,
            ex=IDEMPOTENCY_LOCK_TTL_SECONDS,
        )
        if acquired:
            return None

        raw = client.get(key)
        if not raw:
            return None
        record = json.loads(raw)
        if record.get("status") == "done" and isinstance(record.get("data"), dict):
            return record["data"]
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A request with this Idempotency-Key is currently being processed",
        )
    except HTTPException:
        raise
    except (RedisError, OSError, ValueError) as exc:
        logger.warning("Redis idempotency check failed for %s, bypassing: %s", key, exc)
        return None


def complete_idempotent_request(owner_id: int, idempotency_key: str, response_data: dict[str, Any]) -> None:
    """写库成功后保存幂等回放快照（TTL 5 分钟）。"""
    key = _idem_key(owner_id, idempotency_key)
    try:
        get_redis_client().setex(
            key,
            IDEMPOTENCY_RESULT_TTL_SECONDS,
            json.dumps({"status": "done", "data": response_data}, ensure_ascii=False, default=str),
        )
    except (RedisError, OSError) as exc:
        logger.warning("Redis idempotency store failed for %s: %s", key, exc)


def abort_idempotent_request(owner_id: int, idempotency_key: str) -> None:
    """写库失败时释放占位锁，允许客户端安全重试。"""
    key = _idem_key(owner_id, idempotency_key)
    try:
        get_redis_client().delete(key)
    except (RedisError, OSError) as exc:
        logger.warning("Redis idempotency cleanup failed for %s: %s", key, exc)
