"""
业务服务共用的数据库访问基础类。

有外层事务时沿用调用方的连接，便于把多项业务更新一起提交。
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from psycopg import AsyncConnection

from app.infrastructure.database import Database


class BaseService:
    def __init__(self, db: Database) -> None:
        """
        保存业务数据库访问对象。

        Args:
            db: 业务数据库访问对象。
        """
        self.db = db

    @asynccontextmanager
    async def transaction(self, conn: AsyncConnection[Any] | None = None) -> AsyncIterator[AsyncConnection[Any]]:
        """
        获取当前操作使用的事务连接。

        Args:
            conn: 已有事务连接，省略时由本方法开启新的事务。

        Returns:
            在异步上下文内提供可执行 SQL 的连接。
        """
        if conn is not None:
            yield conn
        else:
            async with self.db.transaction() as new_conn:
                yield new_conn
