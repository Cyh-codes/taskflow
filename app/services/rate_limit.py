"""基于 Redis Sorted Set (ZSet) 的滑动窗口限流服务（防爆破 / 防昂贵 LLM 接口被刷）。

核心原理（面试高频考点）：
- 每个请求以毫秒时间戳作为 ZSet 的 score，唯一请求号作为 member；
- 通过 Redis Pipeline 清理过期窗口外记录 (ZREMRANGEBYSCORE) + 统计当前窗口计数 (ZCARD)；
- 超过阈值时返回标准 HTTP 429 Too Many Requests 与 Retry-After 响应头；
- Fail-Open 容错：Redis 断连时捕获异常并放行，绝不因限流组件故障拖垮主业务。
"""

import logging
import math
import time
import uuid

from fastapi import HTTPException, status
from redis.exceptions import RedisError

from app.services.cache import get_redis_client

logger = logging.getLogger(__name__)


def check_sliding_window_rate_limit(
    scope: str,
    identifier: str,
    *,
    limit: int,
    window_seconds: int,
) -> dict[str, int]:
    """执行滑动窗口限流检查；超限抛出 429 + Retry-After，正常返回剩余配额元数据。"""
    key = f"taskflow:rl:{scope}:{identifier}"
    now_ms = int(time.time() * 1000)
    window_ms = window_seconds * 1000
    cutoff_ms = now_ms - window_ms
    member = f"{now_ms}:{uuid.uuid4().hex[:8]}"

    try:
        client = get_redis_client()
        pipe = client.pipeline(transaction=True)
        pipe.zremrangebyscore(key, 0, cutoff_ms)
        pipe.zcard(key)
        pipe.zrange(key, 0, 0, withscores=True)
        _, current_count, oldest_entries = pipe.execute()

        if int(current_count) >= limit:
            retry_after = window_seconds
            if oldest_entries:
                oldest_ms = int(oldest_entries[0][1])
                remaining_ms = max(1000, (oldest_ms + window_ms) - now_ms)
                retry_after = math.ceil(remaining_ms / 1000)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded for {scope}: max {limit} requests per {window_seconds}s",
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                },
            )

        write_pipe = client.pipeline(transaction=True)
        write_pipe.zadd(key, {member: now_ms})
        write_pipe.expire(key, window_seconds + 1)
        write_pipe.execute()

        return {
            "limit": limit,
            "remaining": max(0, limit - int(current_count) - 1),
            "window_seconds": window_seconds,
        }
    except HTTPException:
        raise
    except (RedisError, OSError) as exc:
        logger.warning("Redis rate limiter unavailable for %s, failing open: %s", key, exc)
        return {"limit": limit, "remaining": limit, "window_seconds": window_seconds}
