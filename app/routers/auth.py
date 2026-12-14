"""
[Day 1 · 文件 5/7] 认证路由：注册、登录、获取当前用户 (目标约 50~60 行自主代码)

router = APIRouter(prefix="/api/auth", tags=["Auth 认证"])

你要实现的 3 个接口：
1. POST /api/auth/register (status_code=201, response_model=UserOut)
   - 接收 UserRegister
   - 查询 username 是否已存在 -> 已存在抛 409 Conflict
   - get_password_hash 加密后入库，commit + refresh 后返回 UserOut

2. POST /api/auth/login (response_model=TokenOut)
   - 参数使用 form_data: OAuth2PasswordRequestForm = Depends()（兼容 Swagger 右上角 Authorize 按钮！）
   - 查用户 + verify_password -> 失败统一抛 401（不要区分“用户不存在”和“密码错误”，防撞库枚举！）
   - 签发 create_access_token(subject=user.username) 返回 TokenOut

3. GET /api/auth/me (response_model=UserOut)
   - 通过 current_user: User = Depends(get_current_user) 直接返回当前用户信息
"""

# TODO: 在下方独立手敲认证路由
