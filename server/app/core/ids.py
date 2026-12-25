"""
业务编号和时间工具。

随机编号适用于独立记录，稳定编号适用于同一组输入需要复用标识的场景。
"""

from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid5


NAMESPACE = UUID("f2fbf24c-fb62-4af0-945c-d1bfc27d1f24")


def new_id(prefix: str) -> str:
    """
    生成带业务前缀的随机编号。

    Args:
        prefix: 编号的业务前缀，例如 proj 或 draft。

    Returns:
        由前缀和 UUID 组成的字符串。
    """
    return f"{prefix}_{uuid4().hex}"


def stable_id(prefix: str, *parts: str) -> str:
    """
    按业务前缀和有序输入生成稳定编号。

    Args:
        prefix: 编号的业务前缀，例如 proj 或 draft。
        *parts: 按顺序参与计算的稳定业务标识。

    Returns:
        同一组输入对应的编号，供成品组合等记录复用。
    """
    return f"{prefix}_{uuid5(NAMESPACE, ':'.join(parts)).hex}"


def utcnow() -> datetime:
    """返回当前的 UTC 时间。"""
    return datetime.now(UTC)


def iso_now() -> str:
    """返回当前时间的 ISO 格式字符串。"""
    return utcnow().isoformat()
