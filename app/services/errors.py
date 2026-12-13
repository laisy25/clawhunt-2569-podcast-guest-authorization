"""领域错误：服务层抛 ServiceError，接口层统一转成 {code, message} 响应。"""

from __future__ import annotations


class ServiceError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class NotFoundError(ServiceError):
    def __init__(self, message: str = "授权书不存在或不属于当前机构") -> None:
        super().__init__("not_found", message, 404)


class ConflictError(ServiceError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message, 409)


class ValidationError(ServiceError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message, 422)
