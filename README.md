# TaskFlow —— 轻量级敏捷任务看板后端服务

> 基于 **FastAPI + SQLAlchemy 2.0 + PostgreSQL 16 + Redis 7** 构建的多用户敏捷项目与任务看板后端服务，聚焦**关系型数据库建模、水平越权安全防御、PostgreSQL 查询性能实证优化、Redis Cache-Aside 缓存以及异步 SSE 流式 AI 周报**。

![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)
![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-2.0-D71F00)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-7-DC382D?logo=redis&logoColor=white)
![Status](https://img.shields.io/badge/Status-Initial%20Scaffold%20%2F%20WIP-orange)

---

## 一、项目状态说明

> **当前阶段：`Initial Scaffold`（初始工程骨架与基础编排已就绪，核心业务模块按阶段逐步实现中）**
>
> 本仓库目前包含完整的环境编排（Docker Compose / Dockerfile）、配置加载（`pydantic-settings`）、依赖锁定以及核心模块接口设计桩文件；所有业务逻辑、性能优化对比实验与自动化测试将随开发阶段持续提交，真实实测数据待对应阶段完成后回填。

---

## 二、架构设计与技术选型

```mermaid
flowchart LR
    Client["Client / Swagger UI"] --> API["FastAPI App<br/>OAuth2 + JWT 鉴权 / Pydantic v2 校验"]
    API --> Guard["资源归属校验<br/>owner_id 水平越权防御"]
    Guard --> ORM["SQLAlchemy 2.0 ORM<br/>连接池 + selectinload + 游标分页"]
    ORM --> PG[("PostgreSQL 16<br/>users / projects / tasks / comments")]
    API --> Cache["Redis 7 Cache-Aside<br/>看板统计缓存 + 写删失效 + 宕机降级"]
    API --> SSE["httpx.AsyncClient + SSE<br/>非阻塞流式调用本地 Ollama / OpenAI 兼容接口"]
```

| 层级 | 技术选型 | 核心考量 |
| :--- | :--- | :--- |
| **Web 框架与校验** | FastAPI + Pydantic v2 + `pydantic-settings` | 原生异步路由、强类型 `Literal` 枚举校验、输入/输出模型隔离脱敏、`.env` 零硬编码配置 |
| **数据持久层** | SQLAlchemy 2.0 + `psycopg2` + PostgreSQL 16 | 连接池保活（`pool_pre_ping` / `pool_recycle`）、一对多级联约束、B-Tree 联合索引与游标分页优化 |
| **安全与鉴权** | `passlib[bcrypt]` + `python-jose` (HS256 JWT) | 随机盐慢哈希存储密码、无状态 Bearer Token、`owner_id` 强绑定防水平越权 |
| **缓存层** | Redis 7 (`redis-py`) | 看板聚合统计接入 Cache-Aside，写操作主动失效，Redis 异常时优雅降级直连 DB |
| **AI 异步流式** | `httpx.AsyncClient` + `StreamingResponse` (SSE) | 异步流式调用本地 Ollama 或 OpenAI 兼容模型生成项目周报，带超时熔断且不阻塞事件循环 |
| **测试与部署** | `pytest` + Docker Compose + Dockerfile | 覆盖鉴权、越权拦截、状态流转与分页连续性的端到端接口测试；容器化一键拉起依赖 |

---

## 三、数据模型设计（4 张核心关系表）

```text
users (1) ──────────< projects (N) ──────────< tasks (N) ──────────< comments (N)
  │                                               ▲                      ▲
  └───────────────── owner_id (1:N) ──────────────┘                      │
  └───────────────── author_id (1:N) ────────────────────────────────────┘
```

- **`users`**：用户基础信息（`username` 唯一索引、`bcrypt` 加盐密码哈希、`created_at`）。
- **`projects`**：项目看板（归属 `owner_id`，与 `tasks` 一对多级联删除）。
- **`tasks`**：任务项（状态 `TODO` / `IN_PROGRESS` / `DONE`、优先级 `LOW` / `MEDIUM` / `HIGH`、归属 `project_id` 与 `owner_id`，预留 `(owner_id, status, id)` 联合索引用于性能对比实验）。
- **`comments`**：任务评论（关联 `task_id` 与 `author_id`，用于验证 `selectinload` 消除 ORM N+1 查询）。

---

## 四、开发路线图（Roadmap）

### 已完成（基础设施与工程骨架）
- [x] `docker-compose.yml`（PostgreSQL 16 + Redis 7 容器编排与健康检查）与 `Dockerfile`
- [x] `requirements.txt` 依赖清单与 `bcrypt<4.1.0` 兼容性锁定
- [x] `.env.example` 环境配置模板与 `app/config.py`（`pydantic-settings` 全局配置加载）
- [x] 核心模块目录与 Phase 1 接口设计桩文件

### Phase 1：后端地基、安全鉴权与项目看板
- [ ] `app/database.py`：SQLAlchemy 2.0 连接池与 `get_db` 会话生命周期管理
- [ ] `app/models.py`：`User` / `Project` / `Task` / `Comment` 四表 ORM 定义与级联关系
- [ ] `app/schemas.py`：Pydantic v2 请求校验与响应脱敏模型
- [ ] `app/auth.py`：`bcrypt` 密码哈希、JWT 签发与 `get_current_user` 鉴权拦截器
- [ ] `app/routers/auth.py`：`POST /api/auth/register`（409 冲突）、`/login`（OAuth2 表单）、`GET /api/auth/me`
- [ ] `app/routers/projects.py`：项目 CRUD 与基于 `owner_id` 的水平越权防御（返回 `404`）
- [ ] `app/main.py`：`lifespan` 建表初始化、路由挂载与 `GET /health` 数据库连通探针

### Phase 2：任务 CRUD、评论与 PostgreSQL 性能对比实验
- [ ] `app/routers/tasks.py`：任务 CRUD（防跨项目越权）、评论接口、游标分页（`cursor_id`）与 `selectinload` 预加载
- [ ] `scripts/seed_benchmark_data.py`：批量构造 5 万~10 万级测试任务数据
- [ ] `scripts/exp_db_perf.py`：联合索引 `EXPLAIN ANALYZE`、深分页 vs 游标分页、ORM N+1 SQL 计数对比实验

### Phase 3：Redis 缓存、异步 SSE AI 周报与自动化测试
- [ ] `app/services/cache.py`：看板统计 Redis Cache-Aside、写删失效与宕机降级
- [ ] `app/services/ai_summary.py`：`POST /api/projects/{id}/ai-summary` 异步 SSE 流式周报与超时熔断
- [ ] `tests/test_api.py`：`pytest` 全链路认证、越权、分页与状态流转自动化测试

---

## 五、计划实证验收矩阵（实测数据待回填）

> 所有指标均以真实环境运行日志为准，待 Phase 2 ~ Phase 3 完成后补充实测截图与数据。

| 验证维度 | 实验方案 | 当前状态 |
| :--- | :--- | :---: |
| **水平越权防御** | 账号 B 持有效 JWT 访问/删除账号 A 的项目与任务，验证稳定返回 `404` | 待实测 |
| **PostgreSQL 联合索引** | 5 万~10 万条 `tasks` 数据下，对 `(owner_id, status, id)` 加 B-Tree 索引前后 `EXPLAIN ANALYZE`（`Seq Scan` → `Index Scan`）与耗时对比 | 待实测 |
| **深分页优化** | `OFFSET 50000 LIMIT 20` vs 游标分页 `WHERE owner_id=$1 AND id < $2 ORDER BY id DESC LIMIT 20` | 待实测 |
| **ORM N+1 修复** | 开启 SQLAlchemy SQL 监听，对比普通查询 `1+N` 条 SQL 与 `selectinload` 的 `2` 条 SQL | 待实测 |
| **缓存与异步 SSE** | Redis 冷/热延迟与写删失效验证；AI 周报 SSE 流式输出期间并发 `/health` 零阻塞验证 | 待实测 |

---

## 六、项目结构（当前骨架）

```text
taskflow/
├── app/
│   ├── __init__.py
│   ├── config.py              # Pydantic Settings 全局配置（从 .env 加载）
│   ├── database.py            # [Stub] SQLAlchemy 2.0 连接池与 get_db 依赖
│   ├── models.py              # [Stub] User / Project / Task / Comment ORM 模型
│   ├── schemas.py             # [Stub] Pydantic v2 输入校验与脱敏响应契约
│   ├── auth.py                # [Stub] bcrypt 加密与 JWT 鉴权拦截器
│   ├── main.py                # [Stub] FastAPI 应用入口、lifespan 与 /health
│   ├── routers/
│   │   ├── __init__.py
│   │   ├── auth.py            # [Stub] 注册、登录、/me 路由
│   │   └── projects.py        # [Stub] 项目看板 CRUD 与越权防御路由
│   └── services/
│       └── __init__.py        # 预留：Redis 缓存与 SSE AI 周报服务
├── tests/
│   └── __init__.py            # 预留：pytest 接口测试套件
├── .env.example               # 环境变量模板（PostgreSQL / Redis / JWT / LLM）
├── .gitignore                 # 忽略规则
├── Dockerfile                 # 应用容器构建配置
├── docker-compose.yml         # PostgreSQL 16 + Redis 7 本地依赖编排
├── requirements.txt           # Python 依赖清单
└── README.md                  # 项目说明文档
```

---

## 七、快速开始

### 1. 准备虚拟环境与依赖

```bash
python -m venv .venv

# Linux / macOS
source .venv/bin/activate
# Windows PowerShell
# .\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
cp .env.example .env
```

按实际环境修改 `.env` 中的 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET_KEY` 及 `LLM_*` 配置。

### 2. 启动 PostgreSQL 16 与 Redis 7 依赖（本地自建模式）

如本机尚未部署 PostgreSQL / Redis，可直接通过内置编排拉起：

```bash
docker compose up -d
docker compose ps
```

### 3. 启动 API 服务（完成 Phase 1 实现后）

```bash
uvicorn app.main:app --reload
```

启动后可访问：
- Swagger 交互文档：`http://127.0.0.1:8000/docs`
- 健康检查探针：`http://127.0.0.1:8000/health`
