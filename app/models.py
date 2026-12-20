"""
[Day 1 · 文件 2/7] 四张核心关系表 ORM 模型 (目标约 90~110 行自主代码)

你要设计的 4 张表（一对多级联关系）：
1. User (__tablename__ = "users")
   - id (PK), username (String(50), unique, index), hashed_password (String(128)), created_at (UTC DateTime)
   - 关系：projects (1对多 Project), tasks (1对多 Task)

2. Project (__tablename__ = "projects")
   - id (PK), name (String(100), not null), description (Text, nullable)
   - owner_id (FK -> users.id, not null, index)
   - created_at (UTC DateTime)
   - 关系：owner (多对1 User), tasks (1对多 Task, cascade="all, delete-orphan")

3. Task (__tablename__ = "tasks")
   - id (PK), title (String(150), not null), description (Text, nullable)
   - status (String(20), default="TODO")      # TODO / IN_PROGRESS / DONE
   - priority (String(20), default="MEDIUM")  # LOW / MEDIUM / HIGH
   - project_id (FK -> projects.id, not null)
   - owner_id (FK -> users.id, not null)
   - created_at, updated_at (UTC DateTime)
   - 关系：project, owner, comments (1对多 Comment, cascade="all, delete-orphan")
   - ⚠️ Day 2 性能实验伏笔：先不要加 (owner_id, status, id) 联合索引，或者用注释标出，
     等 Day 2 灌完 5 万条数据后，亲手跑一次无索引 EXPLAIN，再加 Index 对比提速效果！

4. Comment (__tablename__ = "comments")
   - id (PK), content (Text, not null)
   - task_id (FK -> tasks.id, not null, index)
   - author_id (FK -> users.id, not null)
   - created_at (UTC DateTime)
   - 关系：task, author
"""


# TODO: 在下方独立手敲你的 4 个 ORM 模型类
from app.database import Base
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func
from datetime import datetime


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    projects: Mapped[list["Project"]] = relationship(back_populates="owner")
    tasks: Mapped[list["Task"]] = relationship(back_populates="owner")
    comments: Mapped[list["Comment"]] = relationship(back_populates="author")

class Project(Base):
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    owner: Mapped["User"] = relationship(back_populates="projects")
    tasks: Mapped[list["Task"]] = relationship(back_populates="project", cascade="all, delete-orphan")

class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        # Day 2 联合索引：覆盖 WHERE owner_id=? AND status=? ORDER BY id DESC 高频看板查询
        Index("idx_tasks_owner_status_id", "owner_id", "status", "id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(150))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="TODO")
    priority: Mapped[str] = mapped_column(String(20), default="MEDIUM")
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    owner: Mapped["User"] = relationship(back_populates="tasks")
    project: Mapped["Project"] = relationship(back_populates="tasks")
    comments: Mapped[list["Comment"]] = relationship(back_populates="task", cascade="all, delete-orphan")

class Comment(Base):
    __tablename__ = "comments"
    id: Mapped[int] = mapped_column(primary_key=True)
    content: Mapped[str] = mapped_column(Text)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now())
    author: Mapped["User"] = relationship(back_populates="comments")
    task: Mapped["Task"] = relationship(back_populates="comments")

