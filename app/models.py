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
