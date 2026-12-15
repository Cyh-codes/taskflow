"""
[Day 1 · 文件 1/7] 数据库连接池与会话依赖注入 (目标约 30~40 行自主代码)

你要实现的目标：
1. 从 app.config 导入 settings，读取 settings.DATABASE_URL。
2. 创建 SQLAlchemy 2.0 Engine：
   - 如果连接的是 sqlite，传入 connect_args={"check_same_thread": False}；
   - 如果连接的是 postgresql（如 postgresql+psycopg2://），开启 pool_pre_ping=True, pool_size=10, max_overflow=20, pool_recycle=1800。
   （思考题：为什么生产数据库连接池一定要开 pool_pre_ping 和 pool_recycle？面试高频题！）
3. 定义 SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)。
4. 定义声明式基类 Base（SQLAlchemy 2.0 推荐 class Base(DeclarativeBase): pass）。
5. 编写 FastAPI 依赖注入生成器 get_db() -> Generator[Session, None, None]：
   - try 块 yield db
   - finally 块 db.close()（思考题：如果请求中途抛异常，finally 为什么能防止连接池耗尽？）
"""

# TODO: 在下方独立手敲你的实现代码
from app.config import settings
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase

if settings.DATABASE_URL.startswith("sqlite"):
    engine = create_engine(settings.DATABASE_URL, connect_args={"check_same_thread": False})
else:
    engine = create_engine(settings.DATABASE_URL, pool_pre_ping = True, pool_size = 10, max_overflow = 20, pool_recycle = 1800)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

class Base(DeclarativeBase):
    pass

def get_db():
    db = SessionLocal()
    try:
        yield db

    finally:
        db.close()