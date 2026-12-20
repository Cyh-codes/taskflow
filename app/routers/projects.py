"""项目看板路由：严格基于 owner_id 的水平越权防御、看板缓存统计与异步 SSE AI 周报。"""

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.config import settings
from app.database import get_db
from app.models import Project, Task, User
from app.schemas import DashboardStatsOut, ProjectCreate, ProjectOut, ProjectUpdate
from app.services.ai_summary import build_weekly_summary_prompt, stream_project_ai_summary
from app.services.cache import compute_board_stats_with_cache, invalidate_stats_cache
from app.services.rate_limit import check_sliding_window_rate_limit

router = APIRouter(prefix="/api/projects", tags=["Projects 看板管理"])


def _get_owned_project_or_404(db: Session, project_id: int, owner_id: int) -> Project:
    """水平越权防御：必须同时匹配 project_id 与 owner_id，越权统一返回 404 防 ID 枚举。"""
    project = db.execute(
        select(Project).where(Project.id == project_id, Project.owner_id == owner_id)
    ).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    return project


@router.post("", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
def create_project(
    payload: ProjectCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Project:
    project = Project(
        name=payload.name,
        description=payload.description,
        owner_id=current_user.id,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


@router.get("", response_model=list[ProjectOut])
def list_projects(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[Project]:
    stmt = (
        select(Project)
        .where(Project.owner_id == current_user.id)
        .order_by(Project.id.desc())
    )
    return list(db.execute(stmt).scalars().all())


@router.get("/{project_id}", response_model=ProjectOut)
def get_project(
    project_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Project:
    return _get_owned_project_or_404(db, project_id, current_user.id)


@router.patch("/{project_id}", response_model=ProjectOut)
def update_project(
    project_id: int,
    payload: ProjectUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Project:
    project = _get_owned_project_or_404(db, project_id, current_user.id)
    updates = payload.model_dump(exclude_unset=True)
    for field, value in updates.items():
        setattr(project, field, value)
    db.commit()
    db.refresh(project)
    return project


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(
    project_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    project = _get_owned_project_or_404(db, project_id, current_user.id)
    db.delete(project)
    db.commit()
    invalidate_stats_cache(current_user.id, project_id=project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{project_id}/stats", response_model=DashboardStatsOut)
def get_project_stats(
    project_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DashboardStatsOut:
    """获取单项目看板统计（走 Redis Cache-Aside，Redis 断连时自动降级直查 DB）。"""
    _get_owned_project_or_404(db, project_id, current_user.id)
    stats = compute_board_stats_with_cache(db, owner_id=current_user.id, project_id=project_id)
    return DashboardStatsOut(**stats)


@router.post("/{project_id}/ai-summary")
async def generate_project_ai_summary(
    project_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> StreamingResponse:
    """异步 SSE 流式生成项目 AI 周报（接入 Redis 滑动窗口限流防刷 + 离开路由前释放 DB Session）。"""
    project = _get_owned_project_or_404(db, project_id, current_user.id)
    check_sliding_window_rate_limit(
        scope="ai_summary",
        identifier=str(current_user.id),
        limit=settings.RATE_LIMIT_AI_MAX,
        window_seconds=settings.RATE_LIMIT_AI_WINDOW_SECONDS,
    )
    tasks = list(
        db.execute(
            select(Task)
            .where(Task.project_id == project.id, Task.owner_id == current_user.id)
            .order_by(Task.id.desc())
            .limit(100)
        )
        .scalars()
        .all()
    )

    # 在离开路由、释放 DB Session 前先完成 Prompt 与元数据快照构建，避免流式期间占用连接池或触发 DetachedInstanceError
    messages = build_weekly_summary_prompt(project, tasks)
    meta = {
        "project_id": project.id,
        "project_name": project.name,
        "task_count": len(tasks),
    }

    return StreamingResponse(
        stream_project_ai_summary(messages=messages, meta=meta),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
