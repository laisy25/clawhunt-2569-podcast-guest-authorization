"""授权书业务逻辑：创建、列表、详情、编辑（签署）、撤销、软删除、下载链接。

所有查询都带 org_id 条件：机构之间数据不可见，跨机构访问一律 404（不暴露"存在但无权"）。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.api.schemas import AuthorizationCreate, AuthorizationUpdate
from app.config import Settings
from app.db.models import (
    EPISODE_PUBLISHED,
    STATUS_DRAFT,
    STATUS_REVOKED,
    STATUS_SIGNED,
    GuestAuthorization,
    PodcastEpisode,
)
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.iam import Actor
from app.services.storage import AssetKeyError, PresignedUrl, presign_get, validate_asset_key

MAX_PAGE_SIZE = 100


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _escape_like(raw: str) -> str:
    """ILIKE 转义：`%`、`_`、`\\` 按字面匹配，避免用户输入变成通配符。"""
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def normalize_channels(channels: list[str]) -> list[str]:
    seen: list[str] = []
    for channel in channels:
        if channel not in seen:
            seen.append(channel)
    return seen


def _validate_asset_key(settings: Settings, asset_key: str | None) -> str | None:
    if asset_key is None:
        return None
    try:
        return validate_asset_key(asset_key, settings.storage)
    except AssetKeyError as exc:
        raise ValidationError("invalid_asset_key", str(exc)) from exc


def _base_query(actor: Actor) -> Select:
    return select(GuestAuthorization).where(
        GuestAuthorization.org_id == actor.org_id,
        GuestAuthorization.deleted_at.is_(None),
    )


def get_row(
    session: Session,
    *,
    actor: Actor,
    authorization_id: uuid.UUID,
    for_update: bool = False,
) -> GuestAuthorization:
    stmt = _base_query(actor).where(GuestAuthorization.id == authorization_id)
    if for_update:
        stmt = stmt.with_for_update()
    row = session.execute(stmt).scalar_one_or_none()
    if row is None:
        raise NotFoundError()
    return row


def create(
    session: Session,
    *,
    actor: Actor,
    payload: AuthorizationCreate,
    settings: Settings,
    now: datetime | None = None,
) -> GuestAuthorization:
    now = now or utcnow()
    asset_key = _validate_asset_key(settings, payload.file_asset_key)
    row = GuestAuthorization(
        org_id=actor.org_id,
        site_id=actor.site_id or _zero_uuid(),
        created_by=actor.user_id,
        guest_display_name=payload.guest_display_name,
        member_company_id=payload.member_company_id,
        scope_voice=payload.scope_voice,
        scope_portrait=payload.scope_portrait,
        scope_program=payload.scope_program,
        usage_channels=normalize_channels(list(payload.usage_channels)),
        valid_from=payload.valid_from,
        valid_until=payload.valid_until,
        signed_at=payload.signed_at,
        file_asset_key=asset_key,
        status=payload.status,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    session.flush()
    return row


def list_page(
    session: Session,
    *,
    actor: Actor,
    status: str | None = None,
    member_company_id: uuid.UUID | None = None,
    guest_name: str | None = None,
    scope_voice: bool | None = None,
    scope_portrait: bool | None = None,
    scope_program: bool | None = None,
    expiring_before: date | None = None,
    expiring_after: date | None = None,
    order: str = "created_desc",
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[GuestAuthorization], int]:
    if page < 1:
        raise ValidationError("invalid_page", "page 从 1 开始")
    if not 1 <= page_size <= MAX_PAGE_SIZE:
        raise ValidationError("invalid_page_size", f"page_size 必须在 1~{MAX_PAGE_SIZE} 之间")

    conditions = [
        GuestAuthorization.org_id == actor.org_id,
        GuestAuthorization.deleted_at.is_(None),
    ]
    if status:
        conditions.append(GuestAuthorization.status == status)
    if member_company_id:
        conditions.append(GuestAuthorization.member_company_id == member_company_id)
    if guest_name:
        conditions.append(
            GuestAuthorization.guest_display_name.ilike(
                f"%{_escape_like(guest_name)}%", escape="\\"
            )
        )
    if scope_voice is not None:
        conditions.append(GuestAuthorization.scope_voice.is_(scope_voice))
    if scope_portrait is not None:
        conditions.append(GuestAuthorization.scope_portrait.is_(scope_portrait))
    if scope_program is not None:
        conditions.append(GuestAuthorization.scope_program.is_(scope_program))
    if expiring_before:
        conditions.append(GuestAuthorization.valid_until.isnot(None))
        conditions.append(GuestAuthorization.valid_until <= expiring_before)
    if expiring_after:
        conditions.append(GuestAuthorization.valid_until.isnot(None))
        conditions.append(GuestAuthorization.valid_until >= expiring_after)

    total = session.execute(
        select(func.count()).select_from(GuestAuthorization).where(*conditions)
    ).scalar_one()

    stmt = select(GuestAuthorization).where(*conditions)
    if order == "created_asc":
        stmt = stmt.order_by(GuestAuthorization.created_at.asc(), GuestAuthorization.id.asc())
    elif order == "valid_until_asc":
        stmt = stmt.order_by(
            GuestAuthorization.valid_until.asc().nulls_last(), GuestAuthorization.id.asc()
        )
    elif order == "valid_until_desc":
        stmt = stmt.order_by(
            GuestAuthorization.valid_until.desc().nulls_last(), GuestAuthorization.id.desc()
        )
    else:
        stmt = stmt.order_by(GuestAuthorization.created_at.desc(), GuestAuthorization.id.desc())

    offset = (page - 1) * page_size
    rows = list(session.execute(stmt.limit(page_size).offset(offset)).scalars())
    return rows, total


def _same_instant(left: datetime, right: datetime) -> bool:
    def _norm(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    return _norm(left) == _norm(right)


def apply_patch(
    session: Session,
    *,
    actor: Actor,
    authorization_id: uuid.UUID,
    payload: AuthorizationUpdate,
    settings: Settings,
    now: datetime | None = None,
) -> GuestAuthorization:
    now = now or utcnow()
    row = get_row(session, actor=actor, authorization_id=authorization_id, for_update=True)
    changes = payload.model_dump(exclude_unset=True)
    expected = changes.pop("expected_updated_at", None)

    if expected is not None and not _same_instant(expected, row.updated_at):
        raise ConflictError("stale_write", "授权书已被他人修改，请刷新后重试")

    if row.status != STATUS_DRAFT:
        raise ConflictError(
            "not_editable",
            "只有 draft 状态的授权书可以编辑；已签署请走撤销接口，已过期请重新签署一份",
        )

    target_status = changes.pop("status", None)
    if "guest_display_name" in changes and not str(changes["guest_display_name"]).strip():
        raise ValidationError("invalid_guest_name", "guest_display_name 不能为空")
    if "usage_channels" in changes:
        changes["usage_channels"] = normalize_channels(list(changes["usage_channels"]))
    if "file_asset_key" in changes:
        changes["file_asset_key"] = _validate_asset_key(settings, changes["file_asset_key"])

    merged = {
        "scope_voice": row.scope_voice,
        "scope_portrait": row.scope_portrait,
        "scope_program": row.scope_program,
        "usage_channels": list(row.usage_channels),
        "valid_from": row.valid_from,
        "valid_until": row.valid_until,
        "signed_at": row.signed_at,
        "file_asset_key": row.file_asset_key,
    }
    merged.update(changes)

    if not (merged["scope_voice"] or merged["scope_portrait"] or merged["scope_program"]):
        raise ValidationError("scope_required", "声音、肖像、节目三项使用范围至少勾选一项")
    if merged["valid_until"] is not None and merged["valid_until"] < merged["valid_from"]:
        raise ValidationError("invalid_valid_range", "valid_until 不能早于 valid_from")
    if not merged["usage_channels"]:
        raise ValidationError("channels_required", "使用渠道至少选择一个")

    if target_status == STATUS_SIGNED:
        if merged["signed_at"] is None or not merged["file_asset_key"]:
            raise ConflictError("signed_incomplete", "签署需要 signed_at 与授权书扫描件 file_asset_key")
        row.status = STATUS_SIGNED
        row.expired_at = None

    for field, value in changes.items():
        setattr(row, field, value)
    row.updated_at = now
    session.flush()
    return row


def revoke(
    session: Session,
    *,
    actor: Actor,
    authorization_id: uuid.UUID,
    reason: str,
    now: datetime | None = None,
) -> GuestAuthorization:
    now = now or utcnow()
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ValidationError("invalid_reason", "撤销原因至少 5 个字，便于日后追溯")
    row = get_row(session, actor=actor, authorization_id=authorization_id, for_update=True)
    if row.status not in (STATUS_DRAFT, STATUS_SIGNED):
        raise ConflictError(
            "invalid_transition", f"当前状态 {row.status} 不能撤销（已撤销/已过期是终态）"
        )
    row.status = STATUS_REVOKED
    row.revoked_reason = reason
    row.revoked_at = now
    row.revoked_by = actor.user_id
    row.updated_at = now
    session.flush()
    return row


def published_episode_ids(session: Session, *, authorization_id: uuid.UUID) -> list[uuid.UUID]:
    rows = session.execute(
        select(PodcastEpisode.id)
        .where(
            PodcastEpisode.guest_authorization_id == authorization_id,
            PodcastEpisode.status == EPISODE_PUBLISHED,
            PodcastEpisode.deleted_at.is_(None),
        )
        .order_by(PodcastEpisode.id)
    ).scalars()
    return list(rows)


def soft_delete(
    session: Session, *, actor: Actor, authorization_id: uuid.UUID, now: datetime | None = None
) -> None:
    now = now or utcnow()
    row = get_row(session, actor=actor, authorization_id=authorization_id, for_update=True)
    if published_episode_ids(session, authorization_id=row.id):
        raise ConflictError(
            "has_published_episodes",
            "该授权书仍关联已发布节目，请先撤下节目或改为撤销授权，不能直接删除",
        )
    row.deleted_at = now
    row.updated_at = now
    session.flush()


def file_url(
    session: Session,
    *,
    actor: Actor,
    authorization_id: uuid.UUID,
    settings: Settings,
    now: datetime | None = None,
) -> PresignedUrl:
    row = get_row(session, actor=actor, authorization_id=authorization_id)
    if row.status == STATUS_REVOKED:
        raise ConflictError("revoked", "授权已撤销，扫描件不再提供下载")
    if not row.file_asset_key:
        raise ConflictError("file_missing", "该授权书还没有上传扫描件")
    return presign_get(
        settings.storage,
        row.file_asset_key,
        expires_in=settings.file_url_ttl_seconds,
        now=now,
    )


def _zero_uuid() -> uuid.UUID:
    return uuid.UUID(int=0)
