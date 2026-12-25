"""
PostgreSQL 业务连接池与异步查询工具。

业务服务通过 Database 访问数据。需要多条 SQL 同时成功时，使用 transaction() 在同一连接上执行。
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool


class Database:
    def __init__(self, dsn: str) -> None:
        """
        配置异步连接池，实际连接由 open() 建立。

        Args:
            dsn: PostgreSQL 连接字符串。
        """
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
        """
        从连接池取出连接并开启事务。正常退出时提交，异常时回滚。

        Returns:
            供上下文内多次执行 SQL 的连接。
        """
        async with self.pool.connection() as conn:
            async with conn.transaction():
                yield conn

    async def fetch_one(self, query: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        """
        执行参数化查询并取出第一条记录。

        Args:
            query: 带占位符的 SQL 语句。
            params: 按占位符顺序传入的查询参数。

        Returns:
            按列名组织的记录，查询无结果时返回 None。
        """
        async with self.pool.connection() as conn:
            cursor = await conn.execute(query, params)
            return await cursor.fetchone()

    async def fetch_all(self, query: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        """
        执行参数化查询并读取全部记录。

        Args:
            query: 带占位符的 SQL 语句。
            params: 按占位符顺序传入的查询参数。

        Returns:
            记录列表，查询无结果时返回空列表。
        """
        async with self.pool.connection() as conn:
            cursor = await conn.execute(query, params)
            return list(await cursor.fetchall())

    async def execute(self, query: str, params: Sequence[Any] = ()) -> int:
        """
        执行参数化 SQL，适合更新记录或检查条件更新是否成功。

        Args:
            query: 带占位符的 SQL 语句。
            params: 按占位符顺序传入的查询参数。

        Returns:
            数据库报告的受影响行数。
        """
        async with self.pool.connection() as conn:
            cursor = await conn.execute(query, params)
            return cursor.rowcount


__all__ = ["Database", "Jsonb"]
