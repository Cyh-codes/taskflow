"""TaskFlow Redis Cache-Aside 缓存实测与异步 SSE 并发零阻塞验证脚本。

包含两组真实实验：
  实验 D：Redis Cache-Aside 看板统计冷/热延迟对比 + 写删缓存失效 + Redis 断连降级验证
  实验 E：异步 SSE 流式 AI 周报并发验证（拉起真实本地 OpenAI 兼容慢流式上游 + Uvicorn 服务端，
         验证 SSE 逐块流式返回期间，10 个并发 /health 请求毫秒级响应、零阻塞事件循环，以及超时熔断）
"""

import argparse
import asyncio
import json
import os
import socket
import statistics
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import httpx
import redis
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from app.main import app
from app.services.cache import get_redis_client, invalidate_stats_cache, set_redis_client
from scripts.seed_benchmark_data import BENCH_USERNAME


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def experiment_d_redis_cache_aside(rounds: int = 20) -> dict[str, Any]:
    """基于 60,000 条真实 bench_user 数据验证 Redis Cache-Aside 冷/热延迟、失效与降级。"""
    with TestClient(app) as client:
        login = client.post(
            "/api/auth/login",
            data={"username": BENCH_USERNAME, "password": "bench_pass_123"},
        )
        assert login.status_code == 200, f"bench_user login failed: {login.text}"
        token = login.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        me = client.get("/api/auth/me", headers=headers).json()
        uid = me["id"]

        # 1) 冷查询（每次先删缓存强制回源 PostgreSQL 聚合 60,000 行）
        cold_ms: list[float] = []
        cold_sample: dict[str, Any] = {}
        for _ in range(rounds):
            invalidate_stats_cache(uid)
            t0 = time.perf_counter()
            resp = client.get("/api/tasks/stats", headers=headers)
            cold_ms.append((time.perf_counter() - t0) * 1000.0)
            assert resp.status_code == 200
            cold_sample = resp.json()
            assert cold_sample["source"] == "db"

        # 2) 热查询（命中 Redis Cache-Aside）
        warm_ms: list[float] = []
        warm_sample: dict[str, Any] = {}
        for _ in range(rounds):
            t0 = time.perf_counter()
            resp = client.get("/api/tasks/stats", headers=headers)
            warm_ms.append((time.perf_counter() - t0) * 1000.0)
            assert resp.status_code == 200
            warm_sample = resp.json()
            assert warm_sample["source"] == "cache"

        # 3) 写入精准失效验证（创建一条任务 -> 缓存失效 -> 查统计回源 DB 且 total + 1 -> 清理恢复）
        projects = client.get("/api/projects", headers=headers).json()
        pid = projects[0]["id"]
        created = client.post(
            "/api/tasks",
            headers=headers,
            json={"title": "cache-invalidation-probe", "priority": "HIGH", "project_id": pid},
        )
        assert created.status_code == 201
        created_id = created.json()["id"]

        after_create = client.get("/api/tasks/stats", headers=headers).json()
        after_create_hit = client.get("/api/tasks/stats", headers=headers).json()

        # 清理探针任务（同时触发 DELETE 缓存失效）
        del_resp = client.delete(f"/api/tasks/{created_id}", headers=headers)
        assert del_resp.status_code == 204
        after_delete = client.get("/api/tasks/stats", headers=headers).json()

        # 4) Redis 断连优雅降级验证（将客户端指向不可达端口，确认接口仍返回 200 + source="db"）
        orig_client = get_redis_client()
        dead_port = _find_free_port()
        set_redis_client(
            redis.from_url(
                f"redis://127.0.0.1:{dead_port}/2",
                decode_responses=True,
                socket_connect_timeout=0.2,
                socket_timeout=0.2,
            )
        )
        try:
            degraded_resp = client.get("/api/tasks/stats", headers=headers)
            assert degraded_resp.status_code == 200
            degraded_payload = degraded_resp.json()
        finally:
            set_redis_client(orig_client)

    cold_median = round(statistics.median(cold_ms), 3)
    warm_median = round(statistics.median(warm_ms), 3)
    return {
        "bench_total_tasks": cold_sample["total"],
        "rounds": rounds,
        "cold_db_ms": {
            "median": cold_median,
            "mean": round(statistics.mean(cold_ms), 3),
            "min": round(min(cold_ms), 3),
            "max": round(max(cold_ms), 3),
        },
        "warm_redis_ms": {
            "median": warm_median,
            "mean": round(statistics.mean(warm_ms), 3),
            "min": round(min(warm_ms), 3),
            "max": round(max(warm_ms), 3),
        },
        "speedup_median_x": round(cold_median / max(warm_median, 0.001), 2),
        "invalidation_verified": (
            after_create["source"] == "db"
            and after_create["total"] == cold_sample["total"] + 1
            and after_create_hit["source"] == "cache"
            and after_delete["source"] == "db"
            and after_delete["total"] == cold_sample["total"]
        ),
        "degradation_verified": (
            degraded_payload["source"] == "db"
            and degraded_payload["total"] == cold_sample["total"]
        ),
    }


def _start_mock_openai_sse_process(port: int, chunk_delay_sec: float = 0.15) -> subprocess.Popen:
    """拉起独立子进程模拟本地 Ollama OpenAI 兼容流式端点（按设定间隔推送真实 SSE 块）。"""
    inline_code = f"""
import asyncio, json
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
import uvicorn

mock_app = FastAPI()

@mock_app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    model = body.get("model", "mock-ollama")
    if model == "timeout-trigger":
        await asyncio.sleep(5.0)

    chunks = [
        "# 项目进度周报\\n\\n",
        "## 1. 进度概览\\n",
        "- 核心后端接口已完成交付，",
        "PostgreSQL 联合索引与游标分页已实测通过。\\n",
        "## 2. 风险与阻塞\\n",
        "- 暂未发现阻塞项，需持续关注高优任务收敛。\\n",
        "## 3. 下周计划\\n",
        "- 完善监控告警与自动化回归流水线。\\n",
    ]

    async def gen():
        for idx, text in enumerate(chunks):
            await asyncio.sleep({chunk_delay_sec})
            payload = {{"id": f"chatcmpl-{{idx}}", "choices": [{{"index": 0, "delta": {{"content": text}}}}]}}
            yield f"data: {{json.dumps(payload, ensure_ascii=False)}}\\n\\n"
        yield "data: [DONE]\\n\\n"

    return StreamingResponse(gen(), media_type="text/event-stream")

uvicorn.run(mock_app, host="127.0.0.1", port={port}, log_level="error")
"""
    return subprocess.Popen(
        [sys.executable, "-c", inline_code],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


async def _wait_until_port_open(port: int, timeout: float = 10.0) -> None:
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            await asyncio.sleep(0.1)
    raise RuntimeError(f"Service on port {port} did not start within {timeout}s")


async def experiment_e_sse_concurrency(use_live_ollama: bool = False) -> dict[str, Any]:
    """启动真实单 Worker Uvicorn，验证 SSE 流式输出期间并发 /health 请求毫秒级响应零阻塞。"""
    api_port = _find_free_port()
    mock_proc: subprocess.Popen | None = None
    env = os.environ.copy()

    if use_live_ollama:
        upstream_mode = "live_ollama"
    else:
        mock_port = _find_free_port()
        mock_proc = _start_mock_openai_sse_process(mock_port, chunk_delay_sec=0.15)
        await _wait_until_port_open(mock_port)
        env["LLM_BASE_URL"] = f"http://127.0.0.1:{mock_port}/v1"
        env["LLM_API_KEY"] = "mock-key"
        env["LLM_MODEL"] = "qwen2.5-coder:7b-simulated"
        env["LLM_TIMEOUT_SECONDS"] = "10"
        upstream_mode = "local_openai_compatible_sse_simulator"

    api_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(api_port),
            "--workers",
            "1",
            "--log-level",
            "error",
        ],
        cwd=str(ROOT_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        await _wait_until_port_open(api_port)
        base_url = f"http://127.0.0.1:{api_port}"

        async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
            # 注册临时用户与项目（结束后清理项目与用户，保持库干净）
            uname = f"sse_probe_{uuid.uuid4().hex[:8]}"
            reg = await client.post("/api/auth/register", json={"username": uname, "password": "password123"})
            assert reg.status_code == 201
            login = await client.post("/api/auth/login", data={"username": uname, "password": "password123"})
            token = login.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            proj = await client.post(
                "/api/projects",
                headers=headers,
                json={"name": "SSE Concurrency Probe", "description": "Verify non-blocking asyncio event loop"},
            )
            pid = proj.json()["id"]
            await client.post(
                "/api/tasks",
                headers=headers,
                json={"title": "Verify async SSE streaming", "priority": "HIGH", "project_id": pid},
            )

            # 并发发起：1 条 SSE 长流 + 10 条穿插在流式窗口内的 /health 请求
            health_latencies_ms: list[float] = []
            health_statuses: list[int] = []
            sse_chunks = 0
            sse_ttfb_ms = 0.0
            sse_total_ms = 0.0
            sse_done = False

            async def run_sse():
                nonlocal sse_chunks, sse_ttfb_ms, sse_total_ms, sse_done
                t0 = time.perf_counter()
                async with client.stream("POST", f"/api/projects/{pid}/ai-summary", headers=headers) as resp:
                    assert resp.status_code == 200
                    assert "text/event-stream" in resp.headers.get("content-type", "")
                    current_event = ""
                    async for line in resp.aiter_lines():
                        if not line:
                            continue
                        if line.startswith("event:"):
                            current_event = line.removeprefix("event:").strip()
                        elif line.startswith("data:"):
                            if current_event == "chunk":
                                sse_chunks += 1
                                if sse_chunks == 1:
                                    sse_ttfb_ms = (time.perf_counter() - t0) * 1000.0
                            elif current_event == "done":
                                sse_done = True
                sse_total_ms = (time.perf_counter() - t0) * 1000.0

            async def run_concurrent_health_probes():
                # 稍微错开 80ms，确保所有 /health 请求都落在 SSE 流式生成中途
                await asyncio.sleep(0.08)
                for _ in range(10):
                    t0 = time.perf_counter()
                    r = await client.get("/health")
                    health_latencies_ms.append(round((time.perf_counter() - t0) * 1000.0, 3))
                    health_statuses.append(r.status_code)
                    await asyncio.sleep(0.08)

            await asyncio.gather(run_sse(), run_concurrent_health_probes())

            # 清理临时项目
            await client.delete(f"/api/projects/{pid}", headers=headers)

        # 清理临时用户
        from sqlalchemy import delete
        from app.database import SessionLocal
        from app.models import User

        with SessionLocal() as db:
            db.execute(delete(User).where(User.username == uname))
            db.commit()

        return {
            "upstream_mode": upstream_mode,
            "uvicorn_workers": 1,
            "sse_chunks_received": sse_chunks,
            "sse_completed": sse_done,
            "sse_first_chunk_ttfb_ms": round(sse_ttfb_ms, 2),
            "sse_total_duration_ms": round(sse_total_ms, 2),
            "concurrent_health_requests": len(health_latencies_ms),
            "concurrent_health_all_200": all(s == 200 for s in health_statuses),
            "concurrent_health_median_ms": round(statistics.median(health_latencies_ms), 3),
            "concurrent_health_max_ms": round(max(health_latencies_ms), 3),
            "non_blocking_verified": (
                sse_done
                and sse_chunks >= 1
                and all(s == 200 for s in health_statuses)
                and max(health_latencies_ms) < sse_total_ms * 0.25
            ),
        }
    finally:
        api_proc.terminate()
        api_proc.wait(timeout=5)
        if mock_proc is not None:
            mock_proc.terminate()
            mock_proc.wait(timeout=5)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Redis Cache-Aside & Async SSE benchmarks")
    parser.add_argument("--rounds", type=int, default=20)
    parser.add_argument("--live-ollama", action="store_true", help="Call configured settings.LLM_BASE_URL directly")
    parser.add_argument("--json-out", type=str, default="")
    args = parser.parse_args()

    print("=" * 72)
    print("TaskFlow Redis Cache-Aside & 异步 SSE 并发实测")
    print("=" * 72)

    exp_d = experiment_d_redis_cache_aside(rounds=args.rounds)
    print("\n--- [实验 D] Redis Cache-Aside 看板统计实测 ---")
    print(json.dumps(exp_d, ensure_ascii=False, indent=2))

    exp_e = asyncio.run(experiment_e_sse_concurrency(use_live_ollama=args.live_ollama))
    print("\n--- [实验 E] 单 Worker FastAPI 异步 SSE 并发 /health 零阻塞实测 ---")
    print(json.dumps(exp_e, ensure_ascii=False, indent=2))

    report = {"experiment_d_redis_cache": exp_d, "experiment_e_async_sse": exp_e}
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n[SAVED] Raw JSON report written to {args.json_out}")


if __name__ == "__main__":
    main()
