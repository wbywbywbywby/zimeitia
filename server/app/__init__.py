"""宠物自媒体运营系统的后端服务。"""

import asyncio
import sys

# psycopg 异步连接在 Windows 上需要 Selector 循环。
DB_LOOP_FACTORY = asyncio.SelectorEventLoop if sys.platform == "win32" else None
