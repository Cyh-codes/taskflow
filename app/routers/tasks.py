"""任务与评论路由：跨项目越权防御、游标分页、selectinload 防 N+1、缓存精准失效。"""

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.auth import get_current_user
from app.database import get_db
from app.models import Comment, Project, Task, User
from app.schemas import (
    CommentCreate,
    CommentOut,
    DashboardStatsOut,
    TaskCreate,
    TaskDetailOut,
    TaskOut,
    TaskPageOut,
    TaskStatus,
    TaskUpdate,
)
from app.services.cache import compute_board_stats_with_cache, invalidate_stats_cache
from app.services.idempotency import (
    abort_idempotent_request,
    begin_idempotent_request,
    complete_idempotent_request,
)

router = APIRouter(prefix="/api/tasks", tags=["Tasks 任务与评论"])


def _assert_owned_project(db: Session, project_id: int, owner_id: int) -> Project:
    """跨项目越权防御：创建任务时必须校验 project_id 归属当前用户。"""
    project = db.execute(
        select(Project).where(Project.id == project_id, Project.owner_id == owner_id)
    ).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    return project


def _get_owned_task_or_404(
    db: Session,
    task_id: int,
    owner_id: int,
    *,
    with_comments: bool = False,
) -> Task:
    """水平越权防御：同时限定 task.id 与 task.owner_id，越权统一返回 404。"""
    stmt = select(Task).where(Task.id == task_id, Task.owner_id == owner_id)
    if with_comments:
        stmt = stmt.options(selectinload(Task.comments))
    task = db.execute(stmt).scalar_one_or_none()
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    return task


@router.get("/stats", response_model=DashboardStatsOut)
def get_board_stats(
    project_id: int | None = Query(default=None, gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DashboardStatsOut:
    """全局或单项目看板聚合统计（Redis Cache-Aside + 宕机直连 DB 降级）。"""
    if project_id is not None:
        _assert_owned_project(db, project_id, current_user.id)
    stats = compute_board_stats_with_cache(db, owner_id=current_user.id, project_id=project_id)
    return DashboardStatsOut(**stats)


@router.post("", response_model=TaskOut, status_code=status.HTTP_201_CREATED)
def create_task(
    payload: TaskCreate,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=128),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Task | TaskOut:
    """创建任务：支持可选 Idempotency-Key 请求头实现 Redis SET NX 幂等防重。"""
    _assert_owned_project(db, payload.project_id, current_user.id)

    clean_idem_key = idempotency_key.strip() if idempotency_key else None
    if clean_idem_key:
        replayed = begin_idempotent_request(current_user.id, clean_idem_key)
        if replayed is not None:
            response.headers["X-Idempotent-Replayed"] = "true"
            return TaskOut.model_validate(replayed)

    task = Task(
        title=payload.title,
        description=payload.description,
        priority=payload.priority,
        project_id=payload.project_id,
        owner_id=current_user.id,
    )
    db.add(task)
    try:
        db.commit()
    except Exception:
        db.rollback()
        if clean_idem_key:
            abort_idempotent_request(current_user.id, clean_idem_key)
        raise

    db.refresh(task)
    invalidate_stats_cache(current_user.id, project_id=task.project_id)
    if clean_idem_key:
        task_out = TaskOut.model_validate(task)
        complete_idempotent_request(current_user.id, clean_idem_key, task_out.model_dump(mode="json"))
        return task_out
    return task


@router.get("", response_model=TaskPageOut)
def list_tasks(
    project_id: int | None = Query(default=None, gt=0),
    status_filter: TaskStatus | None = Query(default=None, alias="status"),
    cursor_id: int | None = Query(default=None, gt=0, description="游标分页：上一页最后一条任务 ID"),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TaskPageOut:
    """游标分页任务列表（WHERE id < cursor_id ORDER BY id DESC）+ selectinload 预加载评论防 N+1。"""
    if project_id is not None:
        _assert_owned_project(db, project_id, current_user.id)

    stmt = (
        select(Task)
        .options(selectinload(Task.comments))
        .where(Task.owner_id == current_user.id)
    )
    if project_id is not None:
        stmt = stmt.where(Task.project_id == project_id)
    if status_filter is not None:
        stmt = stmt.where(Task.status == status_filter)
    if cursor_id is not None:
        stmt = stmt.where(Task.id < cursor_id)

    # 多取 1 条用于 O(1) 判断是否还有下一页，无需额外 COUNT(*)
    stmt = stmt.order_by(Task.id.desc()).limit(limit + 1)
    rows = list(db.execute(stmt).scalars().all())

    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor = items[-1].id if has_more and items else None

    return TaskPageOut(
        items=[TaskDetailOut.model_validate(t) for t in items],
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.get("/{task_id}", response_model=TaskDetailOut)
def get_task(
    task_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Task:
    return _get_owned_task_or_404(db, task_id, current_user.id, with_comments=True)


@router.patch("/{task_id}", response_model=TaskOut)
def update_task(
    task_id: int,
    payload: TaskUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Task:
    task = _get_owned_task_or_404(db, task_id, current_user.id)
    updates = payload.model_dump(exclude_unset=True)
    for field, value in updates.items():
        setattr(task, field, value)
    db.commit()
    db.refresh(task)
    invalidate_stats_cache(current_user.id, project_id=task.project_id)
    return task


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(
    task_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    task = _get_owned_task_or_404(db, task_id, current_user.id)
    project_id = task.project_id
    db.delete(task)
    db.commit()
    invalidate_stats_cache(current_user.id, project_id=project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{task_id}/comments", response_model=CommentOut, status_code=status.HTTP_201_CREATED)
def add_comment(
    task_id: int,
    payload: CommentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Comment:
    task = _get_owned_task_or_404(db, task_id, current_user.id)
    comment = Comment(
        content=payload.content,
        task_id=task.id,
        author_id=current_user.id,
    )
    db.add(comment)
    db.commit()
    db.refresh(comment)
    return comment


@router.get("/{task_id}/comments", response_model=list[CommentOut])
def list_comments(
    task_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[Comment]:
    task = _get_owned_task_or_404(db, task_id, current_user.id)
    stmt = (
        select(Comment)
        .where(Comment.task_id == task.id)
        .order_by(Comment.id.asc())
    )
    return list(db.execute(stmt).scalars().all())
