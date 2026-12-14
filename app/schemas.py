"""
[Day 1 · 文件 3/7] Pydantic v2 请求体与响应体契约 (目标约 80~95 行自主代码)

你要定义的 Schema（注意：绝对不能把 hashed_password 放进任何 Out 模型里！）：
1. Auth 相关：
   - UserRegister: username (min_length=3, max_length=50), password (min_length=6, max_length=64)
   - UserOut: id, username, created_at (开启 model_config = ConfigDict(from_attributes=True))
   - TokenOut: access_token: str, token_type: str = "bearer"

2. Project 相关：
   - ProjectCreate: name (min_length=1, max_length=100), description: Optional[str] = None
   - ProjectOut: id, name, description, owner_id, created_at (from_attributes=True)

3. Task 相关：
   - 用 Literal 强类型约束：
     TaskStatus = Literal["TODO", "IN_PROGRESS", "DONE"]
     TaskPriority = Literal["LOW", "MEDIUM", "HIGH"]
   - TaskCreate: title, description (可选), priority (默认 "MEDIUM"), project_id: int
   - TaskUpdate: title / description / status / priority 全部 Optional（用于 PATCH 局部更新）
   - CommentCreate: content (min_length=1)
   - CommentOut: id, content, task_id, author_id, created_at (from_attributes=True)
   - TaskOut: id, title, description, status, priority, project_id, owner_id, created_at, updated_at (from_attributes=True)
   - TaskDetailOut(TaskOut): 额外带 comments: list[CommentOut] = []（Day 2 N+1 实验要用！）
"""

# TODO: 在下方独立手敲你的 Pydantic v2 模型
