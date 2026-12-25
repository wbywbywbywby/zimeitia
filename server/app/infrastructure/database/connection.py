from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool


class Database:
    def __init__(self, dsn: str) -> None:
        """执行“__init__”这一步业务逻辑。"""
        self.dsn = dsn
        self.pool = AsyncConnectionPool(
            conninfo=dsn,
            min_size=1,
            max_size=12,
            timeout=15,
            open=False,
            kwargs={"row_factory": dict_row},
        )

    async def open(self) -> None:
        """建立数据库连接池。"""
        await self.pool.open()
        await self.pool.wait()

    async def close(self) -> None:
        """关闭连接池并释放数据库连接。"""
        await self.pool.close()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection[Any]]:
        """开启一个数据库事务，结束时自动提交或回滚。"""
        async with self.pool.connection() as conn:
            async with conn.transaction():
                yield conn

    async def fetch_one(self, query: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        """执行查询并取回第一条结果。"""
        async with self.pool.connection() as conn:
            cursor = await conn.execute(query, params)
            return await cursor.fetchone()

    async def fetch_all(self, query: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        """执行查询并取回所有结果。"""
        async with self.pool.connection() as conn:
            cursor = await conn.execute(query, params)
            return list(await cursor.fetchall())

    async def execute(self, query: str, params: Sequence[Any] = ()) -> int:
        """执行写入语句并返回受影响的行数。"""
        async with self.pool.connection() as conn:
            cursor = await conn.execute(query, params)
            return cursor.rowcount


__all__ = ["Database", "Jsonb"]

"""创建数据库连接池，并封装常用的异步查询和事务操作。"""

