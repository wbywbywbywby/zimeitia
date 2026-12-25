from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid5


NAMESPACE = UUID("f2fbf24c-fb62-4af0-945c-d1bfc27d1f24")


def new_id(prefix: str) -> str:
    """生成带业务前缀的随机编号。"""
    return f"{prefix}_{uuid4().hex}"


def stable_id(prefix: str, *parts: str) -> str:
    """根据固定输入生成稳定编号。"""
    return f"{prefix}_{uuid5(NAMESPACE, ':'.join(parts)).hex}"


def utcnow() -> datetime:
    """返回当前的 UTC 时间。"""
    return datetime.now(UTC)


def iso_now() -> str:
    """返回当前时间的 ISO 格式字符串。"""
    return utcnow().isoformat()

"""生成业务编号，并提供统一的时间格式。"""

