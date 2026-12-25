"""
业务错误与条件检查。

业务层使用 DomainError 携带错误码和状态码，API 层负责转成 JSON 响应。
"""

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
        """
        保存业务错误的说明、HTTP 状态和附加信息。

        Args:
            code: 供调用方识别的错误码。
            message: 展示给调用方的错误说明。
            status_code: 业务错误对应的 HTTP 状态码。
            details: 辅助定位问题的额外字段。
        """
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
    """
    检查业务前提。条件不满足时抛出 DomainError。

    Args:
        condition: 必须满足的业务条件。
        code: 供调用方识别的错误码。
        message: 展示给调用方的错误说明。
        status_code: 业务错误对应的 HTTP 状态码。
        details: 辅助定位问题的额外字段。
    """
    if not condition:
        raise DomainError(code, message, status_code=status_code, details=details)
