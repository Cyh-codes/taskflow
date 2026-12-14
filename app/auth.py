"""
[Day 1 · 文件 4/7] 密码加密与无状态 JWT 鉴权拦截器 (目标约 60~70 行自主代码)

你要实现的核心函数：
1. CryptContext(schemes=["bcrypt"], deprecated="auto")
   - get_password_hash(plain_password: str) -> str
   - verify_password(plain_password: str, hashed_password: str) -> bool
   （思考题：为什么 bcrypt 比 MD5/SHA-256 更适合存密码？每次对同一密码加密结果一样吗？）

2. oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")

3. create_access_token(subject: str, expires_minutes: Optional[int] = None) -> str
   - Payload 里放入 {"sub": subject, "exp": UTC当前时间 + timedelta(minutes=...)}
   - 使用 settings.JWT_SECRET_KEY 和 settings.JWT_ALGORITHM 签发

4. get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> User
   - 解析 JWT 取出 sub (username)
   - 任何 JWTError / 缺少 sub / 数据库查无此人 -> 统一抛出 401 HTTPException + WWW-Authenticate: Bearer
   - 返回当前登录的 User ORM 对象
"""

# TODO: 在下方独立手敲你的安全鉴权代码
