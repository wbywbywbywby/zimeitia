from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from psycopg import AsyncConnection

from app.infrastructure.database import Database


class BaseService:
    def __init__(self, db: Database) -> None:
        """执行“__init__”这一步业务逻辑。"""
        self.db = db

    @asynccontextmanager
    async def transaction(self, conn: AsyncConnection[Any] | None = None) -> AsyncIterator[AsyncConnection[Any]]:
        """复用已有事务或创建一个新事务。"""
        if conn is not None:
            yield conn
        else:
            async with self.db.transaction() as new_conn:
                yield new_conn

"""提供业务服务共用的数据库事务小工具。"""

