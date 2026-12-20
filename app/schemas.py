"""Pydantic v2 请求校验与响应脱敏契约。

核心原则：
1. 输入模型与输出模型严格分离，任何 Out 模型绝不暴露 hashed_password。
2. 状态与优先级使用 Literal 强类型枚举，非法值由 FastAPI 自动返回 422。
3. 所有 ORM 响应模型开启 from_attributes=True，直接序列化 SQLAlchemy 对象。
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


# --- Auth 认证相关 ---

class UserRegister(BaseModel):
    username: str = Field(..., min_length=3, max_length=50, description="唯一用户名")
    password: str = Field(..., min_length=6, max_length=64, description="明文密码（入库前 bcrypt 哈希）")


class UserOut(BaseModel):
    id: int
    username: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


# --- Project 项目看板相关 ---

class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)


class ProjectOut(BaseModel):
    id: int
    name: str
    description: str | None
    owner_id: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


# --- Task 任务与评论相关 ---

TaskStatus = Literal["TODO", "IN_PROGRESS", "DONE"]
TaskPriority = Literal["LOW", "MEDIUM", "HIGH"]


class TaskCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=150)
    description: str | None = Field(default=None, max_length=5000)
    priority: TaskPriority = "MEDIUM"
    project_id: int = Field(..., gt=0)


class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=150)
    description: str | None = Field(default=None, max_length=5000)
    status: TaskStatus | None = None
    priority: TaskPriority | None = None


class CommentCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000)


class CommentOut(BaseModel):
    id: int
    content: str
    task_id: int
    author_id: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TaskOut(BaseModel):
    id: int
    title: str
    description: str | None
    status: TaskStatus
    priority: TaskPriority
    project_id: int
    owner_id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TaskDetailOut(TaskOut):
    comments: list[CommentOut] = Field(default_factory=list)


class TaskPageOut(BaseModel):
    """游标分页响应：避免深分页 OFFSET 扫描，利用主键/联合索引有序定位。"""

    items: list[TaskDetailOut]
    next_cursor: int | None = None
    has_more: bool = False


class DashboardStatsOut(BaseModel):
    """看板聚合统计响应，支持 Redis Cache-Aside 与宕机直连 DB 降级。"""

    project_id: int | None = None
    total: int
    todo: int
    in_progress: int
    done: int
    by_priority: dict[str, int]
    source: Literal["cache", "db"] = "db"
