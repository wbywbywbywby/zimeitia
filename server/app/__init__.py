"""宠物自媒体运营系统的后端服务。"""

import asyncio
import sys

# psycopg 异步模式不支持 Windows Proactor 事件循环，统一切换到 Selector 循环。
if sys.platform == "win32" and not isinstance(asyncio.get_event_loop_policy(), asyncio.WindowsSelectorEventLoopPolicy):
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

