import asyncio
from pathlib import Path

import psycopg

from app.bootstrap import create_runtime
from app.config import get_settings


async def migrate() -> None:
    """按顺序执行 SQL 迁移并初始化工作流保存区。"""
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
    asyncio.run(migrate())

"""执行数据库表结构迁移，并初始化工作流检查点存储。"""

