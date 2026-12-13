"""对象存储签名下载链接（S3 协议 SigV4 预签名，GET 方法）。

为什么自己算签名而不是用 SDK：
1. 客户自有云账号的对象存储只要求 S3 兼容（OSS/OBS/MinIO 都支持 presign），
   本模块不引入任何第三方 SDK，也不向境外发送数据；
2. 预签名完全在本地计算，不联网、不带出密钥，测试可离线断言签名与有效期；
3. 有效期由调用方传入并受配置上限约束（默认 600 秒 = 10 分钟）。
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlparse

from app.config import FILE_URL_TTL_SECONDS, StorageConfig

ALGORITHM = "AWS4-HMAC-SHA256"
UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"


class AssetKeyError(ValueError):
    """授权书对象键不合法（越权路径、绝对路径、非法字符）。"""


@dataclass(frozen=True)
class PresignedUrl:
    url: str
    asset_key: str
    expires_in: int
    expires_at: datetime
    bucket: str
    region: str


def validate_asset_key(asset_key: str, cfg: StorageConfig) -> str:
    """只允许 `STORAGE_AUTH_PREFIX` 之下的相对键，挡住目录穿越与桶内越权读取。"""
    if not isinstance(asset_key, str):
        raise AssetKeyError("file_asset_key 必须是字符串")
    key = asset_key.strip()
    if not key:
        raise AssetKeyError("file_asset_key 不能为空")
    if len(key) > 512:
        raise AssetKeyError("file_asset_key 超过 512 字符")
    if key.startswith("/") or key.startswith("\\"):
        raise AssetKeyError("file_asset_key 必须是相对键，不能以 / 开头")
    if "\\" in key or "//" in key or "?" in key or "#" in key:
        raise AssetKeyError("file_asset_key 含非法字符")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in key):
        raise AssetKeyError("file_asset_key 含控制字符")
    segments = key.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        raise AssetKeyError("file_asset_key 含空段或目录穿越")
    if not key.startswith(cfg.key_prefix):
        raise AssetKeyError(f"file_asset_key 必须位于 {cfg.key_prefix} 目录下")
    return key


def _sha256_hex(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret: str, datestamp: str, region: str, service: str) -> bytes:
    k_date = _hmac(("AWS4" + secret).encode("utf-8"), datestamp)
    k_region = _hmac(k_date, region)
    k_service = _hmac(k_region, service)
    return _hmac(k_service, "aws4_request")


def presign_get(
    cfg: StorageConfig,
    asset_key: str,
    *,
    expires_in: int,
    now: datetime | None = None,
) -> PresignedUrl:
    """生成 path-style 的 GET 预签名地址，签名覆盖 host 与全部查询参数。"""
    key = validate_asset_key(asset_key, cfg)
    if int(expires_in) != FILE_URL_TTL_SECONDS:
        raise ValueError(f"下载链接有效期固定为 {FILE_URL_TTL_SECONDS} 秒（10 分钟）")
    expires_in = int(expires_in)

    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    moment = moment.astimezone(timezone.utc)
    amz_date = moment.strftime("%Y%m%dT%H%M%SZ")
    datestamp = moment.strftime("%Y%m%d")

    parsed = urlparse(cfg.endpoint)
    host = parsed.netloc
    if not host:
        raise ValueError("STORAGE_ENDPOINT 缺少主机名")
    base_path = parsed.path.rstrip("/")
    canonical_uri = f"{base_path}/{quote(cfg.bucket, safe='')}/{quote(key, safe='/-_.~')}"

    scope = f"{datestamp}/{cfg.region}/{cfg.service}/aws4_request"
    credential = f"{cfg.access_key_id}/{scope}"
    query = "&".join(
        [
            "X-Amz-Algorithm=" + quote(ALGORITHM, safe=""),
            "X-Amz-Credential=" + quote(credential, safe=""),
            "X-Amz-Date=" + amz_date,
            "X-Amz-Expires=" + str(expires_in),
            "X-Amz-SignedHeaders=host",
        ]
    )
    canonical_request = "\n".join(
        ["GET", canonical_uri, query, f"host:{host}", "", "host", UNSIGNED_PAYLOAD]
    )
    string_to_sign = "\n".join(
        [ALGORITHM, amz_date, scope, _sha256_hex(canonical_request)]
    )
    signature = hmac.new(
        _signing_key(cfg.access_key_secret, datestamp, cfg.region, cfg.service),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    url = f"{cfg.endpoint.rstrip('/')}{canonical_uri}?{query}&X-Amz-Signature={signature}"
    return PresignedUrl(
        url=url,
        asset_key=key,
        expires_in=expires_in,
        expires_at=moment + timedelta(seconds=expires_in),
        bucket=cfg.bucket,
        region=cfg.region,
    )
