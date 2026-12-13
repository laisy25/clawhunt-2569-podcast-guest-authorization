"""FastAPI 依赖：配置、会话、登录态、角色闸门。

角色校验发生在取资源之前：非 podcast_editor / podcast_admin 一律 403，
不会因为资源不存在/已撤销而泄漏"这个 id 存在"的信息。
"""

from __future__ import annotations

from typing import Iterator

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.config import AUTHORIZED_ROLES, Settings
from app.services.iam import Actor, AuthenticationError, actor_from_headers


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db(request: Request) -> Iterator[Session]:
    session: Session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_actor(request: Request, settings: Settings = Depends(get_settings)) -> Actor:
    try:
        return actor_from_headers(request.headers, settings.iam)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=401,
            detail={"code": exc.code, "message": exc.message},
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def require_roles(*allowed: str):
    def dependency(actor: Actor = Depends(get_actor)) -> Actor:
        if not actor.has_any_role(allowed):
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "forbidden_role",
                    "message": f"需要角色 {', '.join(allowed)}；当前角色 {', '.join(sorted(actor.roles)) or '无'}",
                },
            )
        return actor

    return dependency


require_podcast_roles = require_roles(*AUTHORIZED_ROLES)
