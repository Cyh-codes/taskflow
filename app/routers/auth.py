"""认证路由：注册（409 去重）、登录（OAuth2 表单签发 JWT）、当前用户信息。"""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import create_access_token, get_current_user, get_password_hash, verify_password
from app.config import settings
from app.database import get_db
from app.models import User
from app.schemas import TokenOut, UserOut, UserRegister
from app.services.rate_limit import check_sliding_window_rate_limit

router = APIRouter(prefix="/api/auth", tags=["Auth 认证"])


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def register(payload: UserRegister, db: Session = Depends(get_db)) -> User:
    """用户注册：重名返回 409 Conflict，密码经 bcrypt 加盐慢哈希入库。"""
    exists = db.execute(select(User).where(User.username == payload.username)).scalar_one_or_none()
    if exists is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username already registered",
        )

    user = User(
        username=payload.username,
        hashed_password=get_password_hash(payload.password),
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username already registered",
        )
    db.refresh(user)
    return user


@router.post("/login", response_model=TokenOut)
def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
) -> TokenOut:
    """OAuth2 密码表单登录：接入 Redis 滑动窗口限流防撞库，失败统一返回 401 防枚举。"""
    client_ip = request.client.host if request.client else "unknown"
    check_sliding_window_rate_limit(
        scope="login",
        identifier=f"{client_ip}:{form_data.username}",
        limit=settings.RATE_LIMIT_LOGIN_MAX,
        window_seconds=settings.RATE_LIMIT_LOGIN_WINDOW_SECONDS,
    )
    user = db.execute(select(User).where(User.username == form_data.username)).scalar_one_or_none()
    if user is None or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = create_access_token(subject=user.username)
    return TokenOut(access_token=token, token_type="bearer")


@router.get("/me", response_model=UserOut)
def get_me(current_user: User = Depends(get_current_user)) -> User:
    """获取当前已鉴权用户的脱敏资料。"""
    return current_user
