"""
数据库迁移入口。

从 server/ 执行 python -m app.migrate。业务表由 migrations/ 下的 SQL 管理，
LangGraph 检查点表由运行环境初始化。
"""

import asyncio
from pathlib import Path

import psycopg

from app import DB_LOOP_FACTORY
from app.bootstrap import create_runtime
from app.config import get_settings


async def migrate() -> None:
    """
    按文件名顺序执行尚未登记的 SQL 迁移，再检查工作流存储。

    每份脚本与对应版本记录一起提交，重复运行时跳过已登记的版本。
    """
    settings = get_settings()
    migration_dir = Path(__file__).resolve().parent.parent / "migrations"
    async with await psycopg.AsyncConnection.connect(settings.database_dsn) as conn:
        await conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
        for path in sorted(migration_dir.glob("*.sql")):
            cursor = await conn.execute("SELECT 1 FROM schema_migrations WHERE version = %s", (path.name,))
            if await cursor.fetchone():
                continue
            await conn.execute(path.read_text(encoding="utf-8"))
            await conn.execute("INSERT INTO schema_migrations(version) VALUES (%s)", (path.name,))
            print(f"applied {path.name}")
    runtime = await create_runtime(settings, setup_checkpoint=True)
    await runtime.close()
    print("business tables and LangGraph checkpoints are ready")


if __name__ == "__main__":
    asyncio.run(migrate(), loop_factory=DB_LOOP_FACTORY)
