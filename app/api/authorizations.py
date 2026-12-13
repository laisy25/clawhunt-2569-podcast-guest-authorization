"""嘉宾授权书管理接口。

路由前缀：/api/admin/podcast/authorizations
角色：podcast_editor（可增改撤销、可下载）、podcast_admin（额外可软删除、可手工触发扫描）。
"""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_settings, require_podcast_roles, require_roles
from app.api.schemas import (
    AuthorizationCreate,
    AuthorizationList,
    AuthorizationRead,
    AuthorizationUpdate,
    ExpireScanReport,
    FileUrlResponse,
    Ordering,
    RevokeRequest,
)
from app.config import ROLE_ADMIN, Settings
from app.services import authorizations as auth_service
from app.services import expiry as expiry_service
from app.services.iam import Actor

router = APIRouter(prefix="/api/admin/podcast/authorizations", tags=["嘉宾授权书"])


@router.post("", response_model=AuthorizationRead, status_code=status.HTTP_201_CREATED, summary="新建授权书")
def create_authorization(
    payload: AuthorizationCreate,
    actor: Actor = Depends(require_podcast_roles),
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AuthorizationRead:
    row = auth_service.create(session, actor=actor, payload=payload, settings=settings)
    session.commit()
    session.refresh(row)
    return AuthorizationRead.model_validate(row)


@router.get("", response_model=AuthorizationList, summary="授权书列表")
def list_authorizations(
    status_filter: str | None = Query(default=None, alias="status"),
    member_company_id: uuid.UUID | None = Query(default=None),
    guest_name: str | None = Query(default=None, max_length=80),
    scope_voice: bool | None = Query(default=None),
    scope_portrait: bool | None = Query(default=None),
    scope_program: bool | None = Query(default=None),
    expiring_before: date | None = Query(default=None),
    expiring_after: date | None = Query(default=None),
    order: Ordering = Query(default="created_desc"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    actor: Actor = Depends(require_podcast_roles),
    session: Session = Depends(get_db),
) -> AuthorizationList:
    rows, total = auth_service.list_page(
        session,
        actor=actor,
        status=status_filter,
        member_company_id=member_company_id,
        guest_name=guest_name,
        scope_voice=scope_voice,
        scope_portrait=scope_portrait,
        scope_program=scope_program,
        expiring_before=expiring_before,
        expiring_after=expiring_after,
        order=order,
        page=page,
        page_size=page_size,
    )
    return AuthorizationList(
        items=[AuthorizationRead.model_validate(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/expire-scan", response_model=ExpireScanReport, summary="手工触发过期扫描（当前机构）")
def trigger_expire_scan(
    dry_run: bool = Query(default=False),
    today: date | None = Query(default=None, description="补跑历史日期时使用；默认按配置时区取今天"),
    actor: Actor = Depends(require_roles(ROLE_ADMIN)),
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ExpireScanReport:
    scan_date = today or expiry_service.today_in_tz(settings.timezone)
    report = expiry_service.scan_expired(
        session,
        today=scan_date,
        org_id=actor.org_id,
        dry_run=dry_run,
        batch_size=settings.expiry_batch_size,
    )
    session.commit()
    return ExpireScanReport(**report)


@router.get("/{authorization_id}", response_model=AuthorizationRead, summary="授权书详情")
def get_authorization(
    authorization_id: uuid.UUID,
    actor: Actor = Depends(require_podcast_roles),
    session: Session = Depends(get_db),
) -> AuthorizationRead:
    row = auth_service.get_row(session, actor=actor, authorization_id=authorization_id)
    return AuthorizationRead.model_validate(row)


@router.patch("/{authorization_id}", response_model=AuthorizationRead, summary="编辑/签署授权书")
def patch_authorization(
    authorization_id: uuid.UUID,
    payload: AuthorizationUpdate,
    actor: Actor = Depends(require_podcast_roles),
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AuthorizationRead:
    row = auth_service.apply_patch(
        session, actor=actor, authorization_id=authorization_id, payload=payload, settings=settings
    )
    session.commit()
    session.refresh(row)
    return AuthorizationRead.model_validate(row)


@router.post("/{authorization_id}/revoke", response_model=AuthorizationRead, summary="撤销授权")
def revoke_authorization(
    authorization_id: uuid.UUID,
    payload: RevokeRequest,
    actor: Actor = Depends(require_podcast_roles),
    session: Session = Depends(get_db),
) -> AuthorizationRead:
    row = auth_service.revoke(
        session, actor=actor, authorization_id=authorization_id, reason=payload.revoked_reason
    )
    session.commit()
    session.refresh(row)
    return AuthorizationRead.model_validate(row)


@router.get("/{authorization_id}/file-url", response_model=FileUrlResponse, summary="授权书扫描件下载链接")
def get_file_url(
    authorization_id: uuid.UUID,
    actor: Actor = Depends(require_podcast_roles),
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> FileUrlResponse:
    signed = auth_service.file_url(
        session, actor=actor, authorization_id=authorization_id, settings=settings
    )
    return FileUrlResponse(
        url=signed.url,
        asset_key=signed.asset_key,
        method="GET",
        expires_in=signed.expires_in,
        expires_at=signed.expires_at,
        bucket=signed.bucket,
        region=signed.region,
    )


@router.delete("/{authorization_id}", status_code=status.HTTP_204_NO_CONTENT, summary="软删除授权书（仅管理员）")
def delete_authorization(
    authorization_id: uuid.UUID,
    actor: Actor = Depends(require_roles(ROLE_ADMIN)),
    session: Session = Depends(get_db),
) -> Response:
    auth_service.soft_delete(session, actor=actor, authorization_id=authorization_id)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
