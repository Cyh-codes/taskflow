"""TaskFlow FastAPI 应用入口：lifespan 建表初始化、全量路由挂载与 /health 探针。"""

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import text
from sqlalchemy.orm import Session

import app.models  # noqa: F401 - 确保 SQLAlchemy Metadata 注册全部 4 张表模型
from app.database import Base, engine, get_db
from app.routers import auth, projects, tasks


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """启动时自动幂等建表，关闭时释放数据库连接池。"""
    Base.metadata.create_all(bind=engine)
    yield
    engine.dispose()


app = FastAPI(
    title="TaskFlow Agile Board API",
    description="基于 FastAPI + SQLAlchemy 2.0 + PostgreSQL 16 + Redis 7 的敏捷任务看板后端服务",
    version="1.0.0",
    lifespan=lifespan,
)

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
