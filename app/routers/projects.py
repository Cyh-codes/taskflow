"""
[Day 1 · 文件 6/7] 项目看板路由：含水平越权防御 (目标约 55~65 行自主代码)

router = APIRouter(prefix="/api/projects", tags=["Projects 看板管理"])

你要实现的 4 个接口（全部依赖 current_user: User = Depends(get_current_user)）：
1. POST /api/projects (status_code=201, response_model=ProjectOut)
   - 创建属于 current_user.id 的项目

2. GET /api/projects (response_model=list[ProjectOut])
   - 仅返回 owner_id == current_user.id 的项目（按 id 倒序）

3. GET /api/projects/{project_id} (response_model=ProjectOut)
   - ⚠️ 水平越权防御：查询条件必须同时带 Project.id == project_id AND Project.owner_id == current_user.id
   - 查不到统一抛 404（不泄露他人资源是否存在）

4. DELETE /api/projects/{project_id} (status_code=204)
   - 同样强制校验 owner_id == current_user.id，删除后 commit（级联删除其下任务）
"""

# TODO: 在下方独立手敲项目路由
