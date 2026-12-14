"""
[Day 1 · 文件 7/7] FastAPI 应用入口 (目标约 25~35 行自主代码)

你要实现的目标：
1. 创建 FastAPI 实例（title="TaskFlow Agile Board API", version="0.1.0"）。
2. 使用 lifespan（或启动初始化）执行 Base.metadata.create_all(bind=engine) 自动建表
   （提示：确保先导入 app.models，SQLAlchemy 才能扫描到全部表模型！）。
3. 挂载 auth.router 与 projects.router（Day 2 再挂载 tasks.router）。
4. 写一个 GET /health 健康检查接口：执行一次轻量 SELECT 1 探测数据库连通性，返回 {"status": "ok", "db": "connected"}。
"""

# TODO: 在下方独立手敲应用入口
