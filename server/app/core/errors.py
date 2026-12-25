from typing import Any


class DomainError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 409,
        details: dict[str, Any] | None = None,
    ) -> None:
        """执行“__init__”这一步业务逻辑。"""
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


def require(
    condition: bool,
    code: str,
    message: str,
    *,
    status_code: int = 409,
    details: dict[str, Any] | None = None,
) -> None:
    """条件不满足时抛出统一的业务错误。"""
    if not condition:
        raise DomainError(code, message, status_code=status_code, details=details)

"""统一业务错误的表示方式和必需条件检查。"""

