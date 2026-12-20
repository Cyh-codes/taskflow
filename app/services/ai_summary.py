"""异步 SSE 流式 AI 周报生成服务（httpx.AsyncClient + StreamingResponse）。

关键架构考量：
1. 必须使用异步 httpx.AsyncClient，严禁在 async 路由中使用同步 requests，
   否则会阻塞单线程 asyncio 事件循环，导致并发 /health 和其他接口假死。
2. 兼容本地 Ollama (/v1/chat/completions) 及任意 OpenAI 兼容流式接口。
3. 内置连接/读超时熔断：上游超时或断连时输出标准化 SSE error 事件，不中断 ASGI 进程。
"""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.config import settings
from app.models import Project, Task


def build_weekly_summary_prompt(project: Project, tasks: list[Task]) -> list[dict[str, str]]:
    """把项目与任务状态压缩为结构化 Prompt，避免无意义 Token 浪费。"""
    total = len(tasks)
    todo = sum(1 for t in tasks if t.status == "TODO")
    in_progress = sum(1 for t in tasks if t.status == "IN_PROGRESS")
    done = sum(1 for t in tasks if t.status == "DONE")
    high_priority = [t for t in tasks if t.priority == "HIGH" and t.status != "DONE"]

    recent_lines = []
    for t in tasks[:30]:
        recent_lines.append(f"- [{t.status}][{t.priority}] {t.title}")

    user_content = (
        f"项目名称：{project.name}\n"
        f"项目简介：{project.description or '无'}\n"
        f"任务统计：总计 {total} 项 | 待办(TODO) {todo} | 进行中(IN_PROGRESS) {in_progress} | 已完成(DONE) {done}\n"
        f"未完成高优任务数：{len(high_priority)}\n"
        f"近期任务样本（最多 30 条）：\n"
        + ("\n".join(recent_lines) if recent_lines else "- 暂无任务")
        + "\n\n请输出简洁的 Markdown 项目周报，包含：1) 进度概览；2) 风险与阻塞项；3) 下周推进建议。"
    )

    return [
        {
            "role": "system",
            "content": "你是一名资深敏捷项目经理，请严格基于给定看板统计生成简洁、客观的项目周报，不要编造不存在的任务。",
        },
        {"role": "user", "content": user_content},
    ]


def _format_sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def stream_project_ai_summary(
    project: Project | None = None,
    tasks: list[Task] | None = None,
    *,
    messages: list[dict[str, str]] | None = None,
    meta: dict[str, Any] | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    timeout_seconds: float | None = None,
) -> AsyncIterator[str]:
    """以 SSE (Server-Sent Events) 逐块流式转发 LLM 生成的项目周报。

    支持直接传入预构建的 messages/meta 快照，确保流式推送期间不持有数据库 Session。
    """
    resolved_base = (base_url or settings.LLM_BASE_URL).rstrip("/")
    resolved_key = api_key or settings.LLM_API_KEY
    resolved_model = model or settings.LLM_MODEL
    resolved_timeout = float(timeout_seconds if timeout_seconds is not None else settings.LLM_TIMEOUT_SECONDS)

    if messages is None:
        if project is None:
            raise ValueError("Either project or messages must be provided")
        messages = build_weekly_summary_prompt(project, tasks or [])

    if meta is None:
        meta = {
            "project_id": project.id if project is not None else None,
            "project_name": project.name if project is not None else "",
            "model": resolved_model,
            "task_count": len(tasks or []),
        }
    else:
        meta = {**meta, "model": resolved_model}

    url = f"{resolved_base}/chat/completions"
    headers = {
        "Authorization": f"Bearer {resolved_key}",
        "Content-Type": "application/json",
    }
    request_body = {
        "model": resolved_model,
        "messages": messages,
        "stream": True,
        "temperature": 0.2,
    }

    timeout = httpx.Timeout(
        connect=min(5.0, resolved_timeout),
        read=resolved_timeout,
        write=10.0,
        pool=5.0,
    )

    yield _format_sse("meta", meta)

    chunks_emitted = 0
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", url, headers=headers, json=request_body) as resp:
                if resp.status_code >= 400:
                    body_preview = (await resp.aread()).decode("utf-8", errors="replace")[:300]
                    yield _format_sse(
                        "error",
                        {
                            "code": "LLM_HTTP_ERROR",
                            "status_code": resp.status_code,
                            "detail": body_preview or f"Upstream returned HTTP {resp.status_code}",
                        },
                    )
                    return

                async for raw_line in resp.aiter_lines():
                    line = raw_line.strip()
                    if not line or not line.startswith("data:"):
                        continue

                    data_str = line.removeprefix("data:").strip()
                    if data_str == "[DONE]":
                        break

                    try:
                        chunk_obj = json.loads(data_str)
                    except ValueError:
                        continue

                    choices = chunk_obj.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    content = delta.get("content")
                    if content:
                        chunks_emitted += 1
                        yield _format_sse("chunk", {"content": content})

        yield _format_sse("done", {"status": "completed", "chunks": chunks_emitted})

    except httpx.TimeoutException:
        yield _format_sse(
            "error",
            {
                "code": "LLM_TIMEOUT",
                "detail": f"AI 周报生成超过 {resolved_timeout}s 熔断阈值，请稍后重试。",
            },
        )
    except httpx.HTTPError as exc:
        yield _format_sse(
            "error",
            {
                "code": "LLM_UNAVAILABLE",
                "detail": f"无法连接上游 LLM 服务 ({resolved_base}): {type(exc).__name__}",
            },
        )
