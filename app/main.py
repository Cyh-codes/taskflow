"""TaskFlow FastAPI 应用入口：lifespan 建表初始化、可观测性中间件、全量路由挂载与 /health 探针。"""

from contextlib import asynccontextmanager
import json
import logging
import time
import uuid

from fastapi import Depends, FastAPI, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.orm import Session

import app.models  # noqa: F401 - 确保 SQLAlchemy Metadata 注册全部 4 张表模型
from app.database import Base, engine, get_db
from app.routers import auth, projects, tasks

access_logger = logging.getLogger("taskflow.access")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """启动时自动幂等建表，关闭时释放数据库连接池。"""
    Base.metadata.create_all(bind=engine)
    yield
    engine.dispose()


app = FastAPI(
    title="TaskFlow Agile Board API",
    description="基于 FastAPI + SQLAlchemy 2.0 + PostgreSQL 16 + Redis 7 的敏捷任务看板后端服务",
    version="1.1.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def observability_middleware(request: Request, call_next):
    """请求级可观测性中间件：透传/生成 X-Request-ID、记录结构化 JSON 耗时日志并回传响应头。"""
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    start = time.perf_counter()
    response = await call_next(request)
    latency_ms = round((time.perf_counter() - start) * 1000.0, 2)

    response.headers["X-Request-ID"] = request_id
    response.headers["X-Process-Time-Ms"] = str(latency_ms)

    access_logger.info(
        json.dumps(
            {
                "event": "http_request",
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "latency_ms": latency_ms,
            },
            ensure_ascii=False,
        )
    )
    return response


app.include_router(auth.router)
app.include_router(projects.router)
app.include_router(tasks.router)


@app.get("/health", tags=["Health 健康检查"])
def health_check(db: Session = Depends(get_db)) -> dict[str, str]:
    """真实执行 SELECT 1 探测 PostgreSQL 连通性（同步路由运行在线程池，不阻塞 asyncio 事件循环）。"""
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Database unreachable: {type(exc).__name__}",
        )
    return {"status": "ok", "db": "connected"}
