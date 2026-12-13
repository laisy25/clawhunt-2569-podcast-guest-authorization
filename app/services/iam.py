"""S2-IAM 的验签桩：HS256 JWT + 角色声明。

真实 IAM 上线后，本模块保留同样的 claims 契约即可直接替换：
  sub（操作人 UUID）、org_id、site_id、roles（字符串数组）、iss、iat、exp。
本桩不查库、不联网，纯本地验签，因此可以在离线环境跑全套测试。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.config import IamConfig


class AuthenticationError(Exception):
    """缺少、过期或伪造的登录态。`code` 用于接口返回，不暴露校验细节。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Actor:
    """当前操作人。org_id / site_id 一律取自登录态，不信任请求头里的同名值。"""

    user_id: uuid.UUID | None
    org_id: uuid.UUID
    site_id: uuid.UUID | None
    roles: frozenset[str] = field(default_factory=frozenset)

    @property
    def is_admin(self) -> bool:
        return "podcast_admin" in self.roles

    def has_any_role(self, allowed: tuple[str, ...] | list[str]) -> bool:
        return bool(self.roles.intersection(allowed))


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    try:
        return base64.urlsafe_b64decode(segment + padding)
    except (binascii.Error, ValueError) as exc:  # pragma: no cover - 由长度/字符校验兜底
        raise AuthenticationError("invalid_token", "登录态格式不合法") from exc


def _now_ts(now: datetime | None) -> float:
    if now is None:
        return time.time()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.timestamp()


def _require_uuid(value: object, code: str, message: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise AuthenticationError(code, message) from exc


def decode_token(token: str, cfg: IamConfig, *, now: datetime | None = None) -> dict:
    """校验并返回 claims。顺序：结构 → 算法 → 签名 → 时间窗 → 发行方。"""
    parts = token.split(".")
    if len(parts) != 3 or not all(parts):
        raise AuthenticationError("invalid_token", "登录态格式不合法")

    try:
        header = json.loads(_b64url_decode(parts[0]))
        claims = json.loads(_b64url_decode(parts[1]))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AuthenticationError("invalid_token", "登录态格式不合法") from exc
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise AuthenticationError("invalid_token", "登录态格式不合法")

    if str(header.get("alg", "")).upper() != "HS256":
        # 明确拒绝 none / RS256 混用，避免算法替换
        raise AuthenticationError("invalid_token", "不支持的签名算法")

    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    expected = hmac.new(
        cfg.require_secret().encode("utf-8"), signing_input, hashlib.sha256
    ).digest()
    try:
        actual = _b64url_decode(parts[2])
    except AuthenticationError:
        actual = b""
    if not hmac.compare_digest(expected, actual):
        raise AuthenticationError("invalid_token", "登录态签名校验失败")

    now_ts = _now_ts(now)
    leeway = max(0, int(cfg.leeway_seconds))

    exp = claims.get("exp")
    if not isinstance(exp, (int, float)):
        raise AuthenticationError("invalid_token", "登录态缺少有效期")
    if now_ts > float(exp) + leeway:
        raise AuthenticationError("token_expired", "登录态已过期，请重新登录")

    nbf = claims.get("nbf")
    if isinstance(nbf, (int, float)) and now_ts + leeway < float(nbf):
        raise AuthenticationError("invalid_token", "登录态尚未生效")

    iat = claims.get("iat")
    if isinstance(iat, (int, float)) and float(iat) - leeway > now_ts + 300:
        raise AuthenticationError("invalid_token", "登录态签发时间异常")

    if cfg.issuer and claims.get("iss") != cfg.issuer:
        raise AuthenticationError("invalid_token", "登录态发行方不匹配")

    return claims


def actor_from_claims(claims: dict) -> Actor:
    raw_roles = claims.get("roles")
    if isinstance(raw_roles, str):
        roles = {raw_roles}
    elif isinstance(raw_roles, list):
        roles = {str(r) for r in raw_roles}
    else:
        roles = set()
    return Actor(
        user_id=_require_uuid(claims["sub"], "invalid_token", "登录态缺少操作人") if claims.get("sub") else None,
        org_id=_require_uuid(claims.get("org_id"), "invalid_token", "登录态缺少 org_id"),
        site_id=(
            _require_uuid(claims["site_id"], "invalid_token", "登录态 site_id 不合法")
            if claims.get("site_id")
            else None
        ),
        roles=frozenset(roles),
    )


def actor_from_token(token: str, cfg: IamConfig, *, now: datetime | None = None) -> Actor:
    return actor_from_claims(decode_token(token, cfg, now=now))


def bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise AuthenticationError("unauthenticated", "缺少登录态")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthenticationError("unauthenticated", "登录态格式不合法")
    return token.strip()


def actor_from_headers(headers, cfg: IamConfig, *, now: datetime | None = None) -> Actor:
    """IAM_MODE=header 内网联调模式。

    只允许在受信内网/本地启用；生产必须 token 模式，否则任何人都能自报角色。
    """
    if cfg.mode == "token":
        return actor_from_token(bearer_token(headers.get("authorization")), cfg, now=now)

    roles = {r.strip().lower() for r in (headers.get("x-actor-roles") or "").split(",") if r.strip()}
    if not roles:
        raise AuthenticationError("unauthenticated", "缺少 X-Actor-Roles")
    actor_id = headers.get("x-actor-id") or None
    return Actor(
        user_id=uuid.UUID(actor_id) if actor_id else None,
        org_id=_parse_uuid_header(headers, "x-org-id"),
        site_id=_parse_uuid_header(headers, "x-site-id") if headers.get("x-site-id") else None,
        roles=frozenset(roles),
    )


def _parse_uuid_header(headers, name: str) -> uuid.UUID:
    raw = headers.get(name)
    if not raw:
        raise AuthenticationError("unauthenticated", f"缺少 {name}")
    try:
        return uuid.UUID(str(raw))
    except ValueError as exc:
        raise AuthenticationError("unauthenticated", f"{name} 不是合法 UUID") from exc
