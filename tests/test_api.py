"""TaskFlow 全链路端到端自动化测试套件（直连真实 PostgreSQL 16 + Redis 7）。

按能力拆分为 12 个独立用例，覆盖认证、越权防御、CRUD、状态流转、游标分页、
selectinload 防 N+1、Redis Cache-Aside 失效与降级、以及异步 SSE 熔断。
"""

import socket
import uuid

import httpx
import pytest
import redis
from fastapi.testclient import TestClient
from sqlalchemy import delete, event

from app.database import SessionLocal, engine
from app.main import app
from app.models import Comment, Project, Task, User
from app.services import ai_summary as ai_summary_module
from app.services.cache import get_redis_client, invalidate_stats_cache, set_redis_client


def _register_and_login(client: TestClient, prefix: str = "u") -> tuple[str, dict[str, str], int]:
    username = f"test_{prefix}_{uuid.uuid4().hex[:10]}"
    password = "secret_password_123"
    reg = client.post("/api/auth/register", json={"username": username, "password": password})
    assert reg.status_code == 201, reg.text
    user_data = reg.json()
    assert "hashed_password" not in user_data

    login = client.post("/api/auth/login", data={"username": username, "password": password})
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    return username, {"Authorization": f"Bearer {token}"}, user_data["id"]


def _cleanup_users(usernames: list[str]) -> None:
    if not usernames:
        return
    with SessionLocal() as db:
        user_ids = [uid for (uid,) in db.query(User.id).filter(User.username.in_(usernames)).all()]
        if user_ids:
            for uid in user_ids:
                invalidate_stats_cache(uid)
            task_ids = [tid for (tid,) in db.query(Task.id).filter(Task.owner_id.in_(user_ids)).all()]
            if task_ids:
                db.execute(delete(Comment).where(Comment.task_id.in_(task_ids)))
            db.execute(delete(Task).where(Task.owner_id.in_(user_ids)))
            db.execute(delete(Project).where(Project.owner_id.in_(user_ids)))
            db.execute(delete(User).where(User.id.in_(user_ids)))
            db.commit()


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def created_usernames():
    names: list[str] = []
    yield names
    _cleanup_users(names)


def test_01_health_check(client: TestClient):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "db": "connected"}


def test_02_register_duplicate_409_and_validation_422(client: TestClient, created_usernames: list[str]):
    username = f"test_reg_{uuid.uuid4().hex[:8]}"
    created_usernames.append(username)

    r1 = client.post("/api/auth/register", json={"username": username, "password": "strongpassword"})
    assert r1.status_code == 201
    assert r1.json()["username"] == username
    assert "hashed_password" not in r1.json()

    r_dup = client.post("/api/auth/register", json={"username": username, "password": "strongpassword"})
    assert r_dup.status_code == 409

    r_short_pw = client.post("/api/auth/register", json={"username": f"{username}_2", "password": "123"})
    assert r_short_pw.status_code == 422


def test_03_login_me_and_401_www_authenticate(client: TestClient, created_usernames: list[str]):
    username = f"test_login_{uuid.uuid4().hex[:8]}"
    created_usernames.append(username)
    client.post("/api/auth/register", json={"username": username, "password": "strongpassword"})

    # 密码错误与用户不存在均统一 401 + WWW-Authenticate: Bearer（防撞库枚举）
    r_bad_pw = client.post("/api/auth/login", data={"username": username, "password": "wrongpassword"})
    assert r_bad_pw.status_code == 401
    assert r_bad_pw.headers.get("www-authenticate") == "Bearer"

    r_missing = client.post("/api/auth/login", data={"username": "no_such_user_xyz", "password": "strongpassword"})
    assert r_missing.status_code == 401
    assert r_missing.headers.get("www-authenticate") == "Bearer"

    # 正常登录 + /me
    r_ok = client.post("/api/auth/login", data={"username": username, "password": "strongpassword"})
    assert r_ok.status_code == 200
    token = r_ok.json()["access_token"]
    assert r_ok.json()["token_type"] == "bearer"

    r_me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r_me.status_code == 200
    assert r_me.json()["username"] == username

    # 伪造 Token / 缺 Token 均返回 401
    r_bad_tok = client.get("/api/auth/me", headers={"Authorization": "Bearer invalid.jwt.token"})
    assert r_bad_tok.status_code == 401
    assert r_bad_tok.headers.get("www-authenticate") == "Bearer"
    assert client.get("/api/auth/me").status_code == 401


def test_04_project_crud_and_cascade_delete(client: TestClient, created_usernames: list[str]):
    u, headers, uid = _register_and_login(client, "proj")
    created_usernames.append(u)

    created = client.post("/api/projects", headers=headers, json={"name": "Alpha", "description": "Init"})
    assert created.status_code == 201
    pid = created.json()["id"]
    assert created.json()["owner_id"] == uid

    listed = client.get("/api/projects", headers=headers)
    assert listed.status_code == 200
    assert any(p["id"] == pid for p in listed.json())

    patched = client.patch(f"/api/projects/{pid}", headers=headers, json={"name": "Alpha v2"})
    assert patched.status_code == 200
    assert patched.json()["name"] == "Alpha v2"

    # 在项目下建任务，验证删项目时级联清除
    t = client.post("/api/tasks", headers=headers, json={"title": "Child task", "project_id": pid})
    assert t.status_code == 201
    tid = t.json()["id"]

    deleted = client.delete(f"/api/projects/{pid}", headers=headers)
    assert deleted.status_code == 204
    assert client.get(f"/api/projects/{pid}", headers=headers).status_code == 404
    assert client.get(f"/api/tasks/{tid}", headers=headers).status_code == 404


def test_05_horizontal_privilege_escalation_project_404(client: TestClient, created_usernames: list[str]):
    u_a, headers_a, _ = _register_and_login(client, "alice_p")
    u_b, headers_b, _ = _register_and_login(client, "bob_p")
    created_usernames.extend([u_a, u_b])

    pid = client.post("/api/projects", headers=headers_a, json={"name": "Alice Secret Board"}).json()["id"]

    assert client.get(f"/api/projects/{pid}", headers=headers_b).status_code == 404
    assert client.patch(f"/api/projects/{pid}", headers=headers_b, json={"name": "Hacked"}).status_code == 404
    assert client.delete(f"/api/projects/{pid}", headers=headers_b).status_code == 404
    assert client.get(f"/api/projects/{pid}/stats", headers=headers_b).status_code == 404
    assert client.post(f"/api/projects/{pid}/ai-summary", headers=headers_b).status_code == 404


def test_06_horizontal_privilege_escalation_task_and_cross_project_404(
    client: TestClient, created_usernames: list[str]
):
    u_a, headers_a, _ = _register_and_login(client, "alice_t")
    u_b, headers_b, _ = _register_and_login(client, "bob_t")
    created_usernames.extend([u_a, u_b])

    pid = client.post("/api/projects", headers=headers_a, json={"name": "Alice Board"}).json()["id"]
    tid = client.post(
        "/api/tasks",
        headers=headers_a,
        json={"title": "Alice Private Task", "priority": "HIGH", "project_id": pid},
    ).json()["id"]

    # Bob 跨项目注入任务 -> 404
    assert (
        client.post("/api/tasks", headers=headers_b, json={"title": "Injected", "project_id": pid}).status_code
        == 404
    )
    # Bob 越权查/改/删/评论 Alice 任务 -> 统一 404
    assert client.get(f"/api/tasks/{tid}", headers=headers_b).status_code == 404
    assert client.patch(f"/api/tasks/{tid}", headers=headers_b, json={"status": "DONE"}).status_code == 404
    assert client.delete(f"/api/tasks/{tid}", headers=headers_b).status_code == 404
    assert (
        client.post(f"/api/tasks/{tid}/comments", headers=headers_b, json={"content": "Hack"}).status_code
        == 404
    )
    # Alice 数据完好
    assert client.get(f"/api/tasks/{tid}", headers=headers_a).json()["status"] == "TODO"


def test_07_task_status_transition_and_enum_validation(client: TestClient, created_usernames: list[str]):
    u, headers, _ = _register_and_login(client, "flow")
    created_usernames.append(u)

    pid = client.post("/api/projects", headers=headers, json={"name": "Flow Board"}).json()["id"]
    tid = client.post(
        "/api/tasks", headers=headers, json={"title": "Implement JWT", "priority": "LOW", "project_id": pid}
    ).json()["id"]

    r1 = client.patch(f"/api/tasks/{tid}", headers=headers, json={"status": "IN_PROGRESS", "priority": "HIGH"})
    assert r1.status_code == 200
    assert r1.json()["status"] == "IN_PROGRESS"
    assert r1.json()["priority"] == "HIGH"

    r2 = client.patch(f"/api/tasks/{tid}", headers=headers, json={"status": "DONE"})
    assert r2.status_code == 200
    assert r2.json()["status"] == "DONE"

    # 非法枚举值由 Pydantic Literal 拒绝
    assert client.patch(f"/api/tasks/{tid}", headers=headers, json={"status": "ARCHIVED"}).status_code == 422
    assert client.patch(f"/api/tasks/{tid}", headers=headers, json={"priority": "CRITICAL"}).status_code == 422


def test_08_cursor_pagination_continuity(client: TestClient, created_usernames: list[str]):
    u, headers, _ = _register_and_login(client, "cursor")
    created_usernames.append(u)

    pid = client.post("/api/projects", headers=headers, json={"name": "Cursor Board"}).json()["id"]
    created_ids = [
        client.post("/api/tasks", headers=headers, json={"title": f"Task {i}", "project_id": pid}).json()["id"]
        for i in range(12)
    ]

    seen: list[int] = []
    cursor: int | None = None
    pages = 0
    while True:
        params = {"project_id": pid, "limit": 5}
        if cursor is not None:
            params["cursor_id"] = cursor
        page = client.get("/api/tasks", headers=headers, params=params).json()
        pages += 1
        seen.extend(item["id"] for item in page["items"])
        if not page["has_more"]:
            assert page["next_cursor"] is None
            break
        cursor = page["next_cursor"]
        assert cursor is not None

    assert pages == 3
    assert seen == list(reversed(created_ids))


def test_09_selectinload_prevents_n_plus_1_on_comments(client: TestClient, created_usernames: list[str]):
    u, headers, _ = _register_and_login(client, "nplus1")
    created_usernames.append(u)

    pid = client.post("/api/projects", headers=headers, json={"name": "Comment Board"}).json()["id"]
    for i in range(10):
        tid = client.post("/api/tasks", headers=headers, json={"title": f"T-{i}", "project_id": pid}).json()["id"]
        c = client.post(f"/api/tasks/{tid}/comments", headers=headers, json={"content": f"Comment {i}"})
        assert c.status_code == 201

    executed_sqls: list[str] = []

    def _on_sql(conn, cursor, statement, parameters, context, executemany):
        executed_sqls.append(statement)

    event.listen(engine, "before_cursor_execute", _on_sql)
    try:
        resp = client.get("/api/tasks", headers=headers, params={"project_id": pid, "limit": 10})
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert len(items) == 10
        assert all(len(it["comments"]) == 1 for it in items)
    finally:
        event.remove(engine, "before_cursor_execute", _on_sql)

    comment_queries = [s for s in executed_sqls if "FROM comments" in s]
    assert len(comment_queries) == 1, f"Expected 1 batched IN query via selectinload, got {len(comment_queries)}"


def test_10_redis_cache_aside_hit_and_mutation_invalidation(client: TestClient, created_usernames: list[str]):
    u, headers, _ = _register_and_login(client, "cache")
    created_usernames.append(u)

    pid = client.post("/api/projects", headers=headers, json={"name": "Cache Board"}).json()["id"]
    t1 = client.post("/api/tasks", headers=headers, json={"title": "T1", "priority": "HIGH", "project_id": pid}).json()

    # 冷查 -> DB；热查 -> Redis
    s1 = client.get(f"/api/projects/{pid}/stats", headers=headers).json()
    assert s1["source"] == "db" and s1["todo"] == 1 and s1["done"] == 0

    s2 = client.get(f"/api/projects/{pid}/stats", headers=headers).json()
    assert s2["source"] == "cache" and s2["todo"] == 1

    # PATCH 变更状态触发缓存精准失效
    assert client.patch(f"/api/tasks/{t1['id']}", headers=headers, json={"status": "DONE"}).status_code == 200
    s3 = client.get(f"/api/projects/{pid}/stats", headers=headers).json()
    assert s3["source"] == "db" and s3["todo"] == 0 and s3["done"] == 1


def test_11_redis_outage_graceful_degradation(client: TestClient, created_usernames: list[str]):
    u, headers, _ = _register_and_login(client, "degrade")
    created_usernames.append(u)

    pid = client.post("/api/projects", headers=headers, json={"name": "Degrade Board"}).json()["id"]
    client.post("/api/tasks", headers=headers, json={"title": "Survive Redis Down", "project_id": pid})

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        dead_port = s.getsockname()[1]

    orig_client = get_redis_client()
    set_redis_client(
        redis.from_url(
            f"redis://127.0.0.1:{dead_port}/2",
            decode_responses=True,
            socket_connect_timeout=0.2,
            socket_timeout=0.2,
        )
    )
    try:
        resp = client.get(f"/api/projects/{pid}/stats", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["source"] == "db"
        assert resp.json()["total"] == 1
    finally:
        set_redis_client(orig_client)


def test_12_ai_summary_sse_streaming_and_timeout_circuit_breaker(
    client: TestClient, created_usernames: list[str], monkeypatch: pytest.MonkeyPatch
):
    u, headers, _ = _register_and_login(client, "sse")
    created_usernames.append(u)

    pid = client.post("/api/projects", headers=headers, json={"name": "AI Board"}).json()["id"]
    client.post("/api/tasks", headers=headers, json={"title": "Finish SSE", "priority": "HIGH", "project_id": pid})

    orig_async_client = httpx.AsyncClient

    def _mock_stream_handler(request: httpx.Request) -> httpx.Response:
        sse_body = (
            'data: {"choices":[{"delta":{"content":"## 本周进度\\n"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"- 已完成 SSE 异步流式输出"}}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_body.encode("utf-8"))

    monkeypatch.setattr(
        ai_summary_module.httpx,
        "AsyncClient",
        lambda *a, **kw: orig_async_client(*a, **{**kw, "transport": httpx.MockTransport(_mock_stream_handler)}),
    )

    with client.stream("POST", f"/api/projects/{pid}/ai-summary", headers=headers) as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")
        raw_text = "".join(resp.iter_text())

    assert "event: meta" in raw_text
    assert "event: chunk" in raw_text
    assert "已完成 SSE 异步流式输出" in raw_text
    assert "event: done" in raw_text

    # 上游读超时 -> 熔断并输出标准化 SSE error 事件，不抛 500
    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Simulated LLM read timeout")

    monkeypatch.setattr(
        ai_summary_module.httpx,
        "AsyncClient",
        lambda *a, **kw: orig_async_client(*a, **{**kw, "transport": httpx.MockTransport(_timeout_handler)}),
    )

    with client.stream("POST", f"/api/projects/{pid}/ai-summary", headers=headers) as resp:
        assert resp.status_code == 200
        timeout_text = "".join(resp.iter_text())

    assert "event: error" in timeout_text
    assert '"LLM_TIMEOUT"' in timeout_text


def test_13_sliding_window_rate_limit_429_and_fail_open(
    client: TestClient, created_usernames: list[str], monkeypatch: pytest.MonkeyPatch
):
    """验证 Redis ZSet 滑动窗口限流超限返回 429 + Retry-After，且 Redis 宕机时 Fail-Open 不拖垮登录。"""
    from app.config import settings

    username = f"test_rl_{uuid.uuid4().hex[:8]}"
    created_usernames.append(username)
    client.post("/api/auth/register", json={"username": username, "password": "strongpassword"})

    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_MAX", 2)
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_WINDOW_SECONDS", 30)

    r1 = client.post("/api/auth/login", data={"username": username, "password": "strongpassword"})
    r2 = client.post("/api/auth/login", data={"username": username, "password": "strongpassword"})
    r3 = client.post("/api/auth/login", data={"username": username, "password": "strongpassword"})
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r3.status_code == 429
    assert int(r3.headers.get("retry-after", "0")) >= 1
    assert r3.headers.get("x-ratelimit-remaining") == "0"

    # Redis 断连时 Fail-Open 放行，避免限流器异常引起登录不可用
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        dead_port = s.getsockname()[1]

    orig_client = get_redis_client()
    set_redis_client(
        redis.from_url(
            f"redis://127.0.0.1:{dead_port}/2",
            decode_responses=True,
            socket_connect_timeout=0.2,
            socket_timeout=0.2,
        )
    )
    try:
        r_fail_open = client.post("/api/auth/login", data={"username": username, "password": "strongpassword"})
        assert r_fail_open.status_code == 200
    finally:
        set_redis_client(orig_client)


def test_14_task_create_idempotency_key_replays_without_duplicate(
    client: TestClient, created_usernames: list[str]
):
    """验证相同 Idempotency-Key 重试 POST /api/tasks 时原样回放首单响应且数据库零重复写入。"""
    u, headers, _ = _register_and_login(client, "idem")
    created_usernames.append(u)

    pid = client.post("/api/projects", headers=headers, json={"name": "Idem Board"}).json()["id"]
    idem_headers = {**headers, "Idempotency-Key": f"req-{uuid.uuid4().hex}"}

    r1 = client.post("/api/tasks", headers=idem_headers, json={"title": "Pay Order #1", "project_id": pid})
    assert r1.status_code == 201
    assert r1.headers.get("x-idempotent-replayed") is None

    r2 = client.post("/api/tasks", headers=idem_headers, json={"title": "Pay Order #1", "project_id": pid})
    assert r2.status_code == 201
    assert r2.headers.get("x-idempotent-replayed") == "true"
    assert r2.json()["id"] == r1.json()["id"]

    # 确认数据库实际只有 1 条任务
    listed = client.get("/api/tasks", headers=headers, params={"project_id": pid}).json()
    assert len(listed["items"]) == 1


def test_15_request_id_and_process_time_observability_headers(client: TestClient):
    """验证请求级可观测性中间件：自动生成与透传 X-Request-ID，并回传处理耗时。"""
    r_auto = client.get("/health")
    assert r_auto.status_code == 200
    assert r_auto.headers.get("x-request-id")
    assert float(r_auto.headers.get("x-process-time-ms", "-1")) >= 0.0

    r_custom = client.get("/health", headers={"X-Request-ID": "trace-abc-999"})
    assert r_custom.status_code == 200
    assert r_custom.headers.get("x-request-id") == "trace-abc-999"

