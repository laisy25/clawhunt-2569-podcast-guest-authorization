"""配置只从环境变量读取：数据库、IAM 验签、对象存储，仓库里不出现任何凭据。

设计要点：
1. 数据库口令、IAM 密钥、对象存储 AccessKey 都没有默认值，缺失即启动失败；
2. `Settings.from_env()` 是唯一装配入口，`repr=False` 让密钥不会被日志/异常栈打出来；
3. 角色白名单与渠道白名单是代码常量（业务规则），不是配置项。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping

ROLE_EDITOR = "podcast_editor"
ROLE_ADMIN = "podcast_admin"
AUTHORIZED_ROLES: tuple[str, ...] = (ROLE_EDITOR, ROLE_ADMIN)

CHANNEL_MINI_PROGRAM = "mini_program"
CHANNEL_PODCAST_PLATFORMS = "podcast_platforms"
CHANNEL_OFFICIAL_ACCOUNT = "official_account"
CHANNEL_VIDEO_CHANNEL = "video_channel"
USAGE_CHANNELS: tuple[str, ...] = (
    CHANNEL_MINI_PROGRAM,
    CHANNEL_PODCAST_PLATFORMS,
    CHANNEL_OFFICIAL_ACCOUNT,
    CHANNEL_VIDEO_CHANNEL,
)

DEFAULT_TIMEZONE = "Asia/Shanghai"
# 需求写死「10 分钟有效」：不是可调区间。任何其他值都视为配置错误，避免上线后被悄悄放宽。
FILE_URL_TTL_SECONDS = 600
DEFAULT_FILE_URL_TTL = FILE_URL_TTL_SECONDS
DEFAULT_KEY_PREFIX = "podcast/authorizations/"


class ConfigError(RuntimeError):
    """配置缺失或不合法；报错信息里只出现环境变量名，不出现值。"""


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


def _require(env: Mapping[str, str], name: str) -> str:
    value = _clean(env.get(name))
    if value is None:
        raise ConfigError(f"缺少环境变量 {name}；该值不允许写进代码、镜像或仓库")
    return value


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = _clean(env.get(name))
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"环境变量 {name} 必须是整数") from exc


@dataclass(frozen=True)
class IamConfig:
    """S2-IAM 对接配置（本单先用接口桩验签，真实 IAM 只需保持同样的 claims 契约）。"""

    mode: str = "token"  # token=A 端登录态；header=内网/本地联调，禁止上生产
    secret: str | None = field(default=None, repr=False)
    issuer: str | None = None
    leeway_seconds: int = 30

    def __post_init__(self) -> None:
        if self.mode not in ("token", "header"):
            raise ConfigError("IAM_MODE 只能是 token 或 header")
        if self.mode == "token" and not self.secret:
            raise ConfigError("IAM_MODE=token 时必须提供 IAM_HS256_SECRET")

    def require_secret(self) -> str:
        if not self.secret:
            raise ConfigError("IAM_HS256_SECRET 缺失")
        return self.secret


@dataclass(frozen=True)
class StorageConfig:
    """S3 兼容对象存储（客户自有云账号：OSS/OBS/MinIO 均走 S3 协议）。"""

    bucket: str
    endpoint: str
    region: str = "cn-hangzhou"
    access_key_id: str = field(default="", repr=False)
    access_key_secret: str = field(default="", repr=False)
    key_prefix: str = DEFAULT_KEY_PREFIX
    service: str = "s3"

    def __post_init__(self) -> None:
        if not self.bucket:
            raise ConfigError("STORAGE_BUCKET 不能为空")
        if not (self.endpoint.startswith("http://") or self.endpoint.startswith("https://")):
            raise ConfigError("STORAGE_ENDPOINT 必须是 http(s) 地址")
        if not self.access_key_id or not self.access_key_secret:
            raise ConfigError("对象存储 AccessKey 缺失（STORAGE_ACCESS_KEY_ID / STORAGE_ACCESS_KEY_SECRET）")
        if not self.key_prefix.endswith("/"):
            raise ConfigError("STORAGE_AUTH_PREFIX 必须以 / 结尾")


@dataclass(frozen=True)
class Settings:
    database_url: str
    iam: IamConfig
    storage: StorageConfig
    timezone: str = DEFAULT_TIMEZONE
    file_url_ttl_seconds: int = DEFAULT_FILE_URL_TTL
    expiry_batch_size: int = 200

    def __post_init__(self) -> None:
        if self.file_url_ttl_seconds != FILE_URL_TTL_SECONDS:
            raise ConfigError(
                f"FILE_URL_TTL_SECONDS 固定为 {FILE_URL_TTL_SECONDS} 秒（10 分钟），"
                "不接受其他值：授权书下载链接的有效期由需求写死"
            )
        if self.expiry_batch_size <= 0 or self.expiry_batch_size > 5000:
            raise ConfigError("EXPIRY_SCAN_BATCH 必须在 1~5000 之间")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        iam = IamConfig(
            mode=(_clean(env.get("IAM_MODE")) or "token").lower(),
            secret=_clean(env.get("IAM_HS256_SECRET")),
            issuer=_clean(env.get("IAM_ISSUER")),
            leeway_seconds=_int(env, "IAM_LEEWAY_SECONDS", 30),
        )
        storage = StorageConfig(
            bucket=_require(env, "STORAGE_BUCKET"),
            endpoint=_clean(env.get("STORAGE_ENDPOINT")) or "",
            region=_clean(env.get("STORAGE_REGION")) or "cn-hangzhou",
            access_key_id=_require(env, "STORAGE_ACCESS_KEY_ID"),
            access_key_secret=_require(env, "STORAGE_ACCESS_KEY_SECRET"),
            key_prefix=_clean(env.get("STORAGE_AUTH_PREFIX")) or DEFAULT_KEY_PREFIX,
        )
        return cls(
            database_url=database_url(env),
            iam=iam,
            storage=storage,
            timezone=_clean(env.get("APP_TIMEZONE")) or DEFAULT_TIMEZONE,
            file_url_ttl_seconds=_int(env, "FILE_URL_TTL_SECONDS", DEFAULT_FILE_URL_TTL),
            expiry_batch_size=_int(env, "EXPIRY_SCAN_BATCH", 200),
        )


def database_url(env: Mapping[str, str] | None = None) -> str:
    """DATABASE_URL 由部署方注入；默认值只指向本地开发实例。"""
    env = os.environ if env is None else env
    return (
        _clean(env.get("DATABASE_URL"))
        or "postgresql+psycopg://postgres@127.0.0.1:5418/clawhunt2569"
    )


@dataclass(frozen=True)
class JobSettings:
    """过期扫描任务只需要库、时区、批量三项；不要求存储/IAM 凭据，避免 cron 机器持有无关密钥。"""

    database_url: str
    timezone: str = DEFAULT_TIMEZONE
    expiry_batch_size: int = 200

    def __post_init__(self) -> None:
        if not 1 <= self.expiry_batch_size <= 5000:
            raise ConfigError("EXPIRY_SCAN_BATCH 必须在 1~5000 之间")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "JobSettings":
        env = os.environ if env is None else env
        return cls(
            database_url=database_url(env),
            timezone=_clean(env.get("APP_TIMEZONE")) or DEFAULT_TIMEZONE,
            expiry_batch_size=_int(env, "EXPIRY_SCAN_BATCH", 200),
        )

