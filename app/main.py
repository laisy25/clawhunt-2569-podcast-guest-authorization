"""应用工厂。

配置与依赖在启动时装配，缺环境变量直接失败（不静默降级）：
    uvicorn app.main:create_app --factory --port 8000
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.authorizations import router as authorizations_router
from app.config import Settings
from app.db.session import build_engine, build_session_factory
from app.services.errors import ServiceError

DESCRIPTION = """创始人播客栏目 · 嘉宾授权书管理。

- 授权范围：声音 / 肖像 / 节目使用；
- 使用渠道：小程序、播客平台、公众号、视频号；
- 期限：valid_from ~ valid_until（为空表示长期）；每日扫描把过期授权置为 expired 并输出受影响节目；
- 扫描件下载链接为 10 分钟有效的对象存储预签名地址，仅 podcast_editor / podcast_admin 可调用。
"""

# 非业务错误（框架层 401/403/404/405 与请求体校验失败）也要给出顶层 code，
# 前端按同一个契约分支即可；FastAPI 原生的 detail 字段保留，兼容既有的 detail 解析。
HTTP_CODE_BY_STATUS = {
    400: "bad_request",
    401: "unauthenticated",
    403: "forbidden_role",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "validation_error",
    500: "internal_error",
    503: "unavailable",
}


def create_app(
    *,
    settings: Settings | None = None,
    engine=None,
    session_factory=None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    if session_factory is None:
        engine = engine or build_engine(settings.database_url)
        session_factory = build_session_factory(engine)

    app = FastAPI(
        title="会员空间平台 · 创始人播客嘉宾授权书",
        version="1.0.0",
        description=DESCRIPTION,
    )
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.engine = engine

    @app.exception_handler(ServiceError)
    async def _service_error_handler(_request: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.message})

    @app.exception_handler(StarletteHTTPException)
    async def _http_error_handler(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """登录态/角色/路由类错误也带顶层 code，同时保留 detail 以兼容 FastAPI 惯例。"""
        detail = exc.detail
        if isinstance(detail, dict) and "code" in detail:
            code = str(detail["code"])
            message = str(detail.get("message", ""))
        else:
            code = HTTP_CODE_BY_STATUS.get(exc.status_code, f"http_{exc.status_code}")
            message = detail if isinstance(detail, str) else "请求失败"
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": code, "message": message, "detail": jsonable_encoder(detail)},
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """请求体/查询参数校验失败：422 + 顶层 code，字段级明细留在 detail/errors。"""
        errors = jsonable_encoder(exc.errors())
        return JSONResponse(
            status_code=422,
            content={
                "code": "validation_error",
                "message": "请求参数校验失败",
                "detail": errors,
                "errors": errors,
            },
        )

    app.include_router(authorizations_router)

    @app.get("/healthz", tags=["运维"], summary="存活探针")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", tags=["运维"], summary="就绪探针（含数据库连通）")
    def readyz(request: Request):
        try:
            with request.app.state.session_factory() as session:
                session.execute(text("select 1"))
        except Exception:  # noqa: BLE001 - 探针只需要区分可用/不可用
            return JSONResponse(status_code=503, content={"status": "db_unavailable"})
        return {"status": "ready"}

    return app
