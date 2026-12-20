# TaskFlow —— 轻量级敏捷任务看板后端服务

> 基于 **FastAPI + SQLAlchemy 2.0 + PostgreSQL 16 + Redis 7** 构建的多用户敏捷项目与任务看板后端服务，聚焦**关系型数据库建模、水平越权安全防御、PostgreSQL 查询性能实证优化、Redis Cache-Aside 缓存以及异步 SSE 流式 AI 周报**。

![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)
![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-2.0-D71F00)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-7-DC382D?logo=redis&logoColor=white)
![Tests](https://img.shields.io/badge/pytest-15%2F15%20PASS-brightgreen)
![CI](https://github.com/Cyh-codes/taskflow/actions/workflows/ci.yml/badge.svg)

---

## 一、架构设计与技术选型

```mermaid
flowchart LR
    Client["Client / Swagger UI"] --> API["FastAPI App<br/>OAuth2 + HS256 JWT / Pydantic v2"]
    API --> Guard["资源归属校验<br/>owner_id 水平越权防御 (404)"]
    Guard --> ORM["SQLAlchemy 2.0 ORM<br/>连接池 + selectinload + 游标分页"]
    ORM --> PG[("PostgreSQL 16<br/>users / projects / tasks / comments<br/>联合索引 (owner_id, status, id)")]
    API --> Cache["Redis 7 Cache-Aside<br/>看板统计缓存 + 写删失效 + 宕机降级"]
    API --> SSE["httpx.AsyncClient + SSE<br/>异步流式周报 + 超时熔断"]
```

| 层级 | 技术选型 | 核心工程考量 |
| :--- | :--- | :--- |
| **Web 框架与校验** | FastAPI + Pydantic v2 + `pydantic-settings` | 输入/输出 Schema 严格脱敏、`Literal` 枚举强校验、`.env` 零硬编码配置 |
| **数据持久层** | SQLAlchemy 2.0 `Mapped` + `psycopg2` + PostgreSQL 16 | `pool_pre_ping`/`pool_recycle` 防失效连接、级联外键、联合索引 `(owner_id, status, id)`、游标分页、`selectinload` |
| **安全与鉴权** | `passlib[bcrypt]` + `python-jose` (HS256 JWT) | 随机盐慢哈希抗彩虹表、统一 401 防用户名枚举、全链路 `owner_id` 越权拦截返回 404 防 ID 枚举 |
| **缓存、限流与幂等** | Redis 7 (`redis-py`) | Cache-Aside 旁路缓存（写删失效 + 宕机降级）、**ZSet 滑动窗口限流**（`429` + `Retry-After` + Fail-Open）、**`Idempotency-Key` 写接口幂等防重**（`SET NX EX`） |
| **AI 异步流式** | `httpx.AsyncClient` + `StreamingResponse` (SSE) | 兼容本地 Ollama / OpenAI 流式接口，离开路由前释放 DB Session，流式输出零阻塞事件循环，内置超时熔断 |
| **可观测性与 CI** | `X-Request-ID` 中间件 + Docker + GitHub Actions | 请求级链路追踪与结构化 JSON 耗时日志、非 root + `HEALTHCHECK` 容器镜像、CI 自动拉起 PG16 + Redis7 跑全量 `pytest`（15/15 PASS） |

---

## 二、核心 API 接口一览

| 模块 | 方法与路径 | 说明 |
| :--- | :--- | :--- |
| **健康检查** | `GET /health` | 真实执行 `SELECT 1` 探测 PostgreSQL 连通性 |
| **认证** | `POST /api/auth/register` | 用户注册（重名返回 `409 Conflict`，密码 bcrypt 加盐存储） |
| **认证** | `POST /api/auth/login` | OAuth2 密码表单登录，失败统一返回 `401` + `WWW-Authenticate: Bearer` |
| **认证** | `GET /api/auth/me` | 获取当前已鉴权用户的脱敏资料（不含 `hashed_password`） |
| **项目看板** | `POST /api/projects` / `GET /api/projects` | 创建/列出当前用户的项目看板 |
| **项目看板** | `GET / PATCH / DELETE /api/projects/{id}` | 单项目查/改/级联删（跨用户越权统一返回 `404`） |
| **看板统计** | `GET /api/projects/{id}/stats` & `GET /api/tasks/stats` | Redis Cache-Aside 聚合统计（带 `source: cache / db`，Redis 断连自动降级） |
| **AI 周报** | `POST /api/projects/{id}/ai-summary` | SSE 流式生成项目周报（`text/event-stream`，带超时熔断） |
| **任务管理** | `POST /api/tasks` | 创建任务（强制校验 `project_id` 归属当前用户，防跨项目注入） |
| **任务管理** | `GET /api/tasks` | 游标分页（`cursor_id` + `limit`）+ `selectinload` 预加载评论防 N+1 |
| **任务管理** | `GET / PATCH / DELETE /api/tasks/{id}` | 单任务详情、状态/优先级局部更新、删除（变更自动失效统计缓存） |
| **任务评论** | `POST / GET /api/tasks/{id}/comments` | 为自有任务添加/查看评论（跨用户返回 `404`） |

---

## 三、真实压测与实证结果（详见 [`BENCHMARK_EVIDENCE.md`](./BENCHMARK_EVIDENCE.md)）

> 基于真实 **PostgreSQL 16.16（90,000 行 `tasks`）+ Redis 7 + 单 Worker Uvicorn** 实测，原始 `EXPLAIN (ANALYZE, BUFFERS)` 与命令见 [`BENCHMARK_EVIDENCE.md`](./BENCHMARK_EVIDENCE.md)。

| 验证维度 | 优化前 / 对照 | 优化后 / 实验 | 实测提升 |
| :--- | :--- | :--- | :--- |
| **水平越权防御（IDOR）** | 账号 B 越权读写/删/评论/跨项目建任务 | 全接口绑定 `owner_id == current_user.id` | **100% 拦截并返回 `404`**（`pytest` 12/12 PASS） |
| **联合索引（列表过滤排序）** | 无索引逆扫主键丢弃 30,040 行，中位 `5.216 ms`（`Buffers: 658`） | `(owner_id, status, id)` 联合索引直达，中位 `0.357 ms`（`Buffers: 5`） | **中位提速 14.61x**（DB Exec **51.5x**） |
| **联合索引（状态计数）** | `Seq Scan` 丢弃 70,000 行，中位 `10.994 ms`（`Buffers: 1487`） | `Index Only Scan` 覆盖索引，中位 `2.918 ms`（`Buffers: 111`） | **中位提速 3.77x**（读页降幅 **92.5%**） |
| **深分页 vs 游标分页** | `OFFSET 50000 LIMIT 20` 中位 `14.861 ms`（`Buffers: 1764`） | `id < cursor LIMIT 20` 中位 `0.337 ms`（`Buffers: 3`） | **中位提速 44.10x**（DB Exec **240.9x**） |
| **ORM N+1 修复** | 50 任务懒加载评论：**51 条 SQL**（`43.234 ms`） | `selectinload` 预加载：**2 条 SQL**（`13.029 ms`） | SQL 压缩 **96.1%**，提速 **3.32x** |
| **Redis Cache-Aside** | 冷查 60,000 行聚合：中位 `35.817 ms` | 命中 Redis 7：中位 `5.328 ms`（含写删失效与断连降级） | **中位提速 6.72x** |
| **异步 SSE 零阻塞** | SSE 周报流耗时 `1260.17 ms`（TTFB `206.11 ms`） | 并发 10 次 `GET /health` 全 200，中位 **`3.728 ms`** | 单 Worker 事件循环 **零阻塞** |

---

## 四、项目结构

```text
taskflow/
├── app/
│   ├── config.py              # Pydantic Settings 全局配置（从 .env 加载）
│   ├── database.py            # SQLAlchemy 2.0 连接池与 get_db 会话生命周期管理
│   ├── models.py              # User / Project / Task / Comment ORM 模型与联合索引
│   ├── schemas.py             # Pydantic v2 输入校验与脱敏响应契约
│   ├── auth.py                # bcrypt 加盐哈希 + HS256 JWT 签发与鉴权拦截器
│   ├── main.py                # FastAPI 应用入口、lifespan 自动建表与 /health 探针
│   ├── routers/
│   │   ├── auth.py            # /api/auth/{register,login,me}
│   │   ├── projects.py        # /api/projects CRUD、水平越权防御、统计与 SSE 周报
│   │   └── tasks.py           # /api/tasks CRUD、游标分页、评论与 selectinload
│   └── services/
│       ├── cache.py           # Redis Cache-Aside、写删精准失效与宕机优雅降级
│       ├── rate_limit.py      # Redis ZSet 滑动窗口限流（429 + Retry-After + Fail-Open）
│       ├── idempotency.py     # Redis SET NX EX 写接口 Idempotency-Key 幂等防重
│       └── ai_summary.py      # httpx.AsyncClient 异步 SSE 流式 AI 周报与超时熔断
├── scripts/
│   ├── seed_benchmark_data.py # 幂等批量灌入 6 万~9 万条压测任务与评论（支持 --clean）
│   ├── exp_db_perf.py         # 联合索引、深分页 vs 游标分页、ORM N+1 实证脚本
│   └── exp_cache_sse.py       # Redis Cache-Aside 与单 Worker SSE 并发零阻塞实证脚本
├── tests/
│   └── test_api.py            # 15 项全链路端到端 pytest 自动化测试
├── .github/workflows/ci.yml   # GitHub Actions CI（PG 16 + Redis 7 全量回归）
├── BENCHMARK_EVIDENCE.md      # 5 组真实压测原始输出与验收证据
├── docker-compose.yml         # PostgreSQL 16 + Redis 7 一键本地依赖编排
├── Dockerfile                 # Python 3.12 镜像构建配置
├── .env.example               # 环境变量模板（严禁提交真实 .env）
└── requirements.txt           # 依赖清单（含 bcrypt<4.1.0 兼容锁定）
```

---

## 五、一键启动与复现实验

### 1. 环境准备

```bash
python -m venv .venv
# Linux / macOS
source .venv/bin/activate
# Windows PowerShell
# .\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
cp .env.example .env
```

如本机尚未运行 PostgreSQL 16 / Redis 7，可用自带编排一键拉起：

```bash
docker compose up -d
```

### 2. 启动 API 服务

```bash
uvicorn app.main:app --reload --port 8001
```

访问 Swagger 文档：`http://127.0.0.1:8001/docs` · 健康探针：`http://127.0.0.1:8001/health`。

### 3. 运行自动化测试与 5 组实证压测

```bash
# 全链路 pytest（12 项用例）
pytest -v

# 批量灌入 90,000 条多租户压测数据（测试完毕可用 --clean 清除）
python scripts/seed_benchmark_data.py --count 60000 --noise 10000

# 实跑 PostgreSQL 联合索引 / 游标分页 / ORM N+1 三大实验
python scripts/exp_db_perf.py --rounds 15

# 实跑 Redis Cache-Aside 与单 Worker SSE 并发零阻塞实验（加 --live-ollama 可直连本地 Ollama）
python scripts/exp_cache_sse.py --rounds 20
```
