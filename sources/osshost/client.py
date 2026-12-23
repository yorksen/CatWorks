#!/usr/bin/env python
# 猫工坊（MaoGongFang）
# Copyright (C) 2026 yorksen, yangsu, 不屑猫
#
# 本文件依据 GNU Affero 通用公共许可证第 3 版（AGPL-3.0）发布：
# 可自由使用、修改与再分发，但衍生作品须同样以 AGPL-3.0 开放对应源码；
# 若通过网络向用户提供服务，须向这些用户提供完整对应源码。
# 商业闭源使用需另行取得商业许可，详见项目根目录 COMMERCIAL-LICENSE.md。
#
# 作者：yorksen, yangsu, 不屑猫
# 日期：2026-12-23
# SPDX-License-Identifier: AGPL-3.0-only
"""client.py — 阿里云 OSS 客户端封装

职责单一：读取四项配置（AccessKey ID / Secret / Bucket / Endpoint），
提供 Endpoint 连接测试、Bucket 创建、本地文件上传签名 URL、对象删除。
签名 URL 有效期 2 小时，覆盖单段视频生成的最长等待时间。
"""

import random
import socket
import ssl
import string
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import certifi

from sources.core import app_config


# macOS Python 3.11+ 默认不信任系统钥匙串的所有根证书，需要显式用 certifi CA 包
# 构造 SSL context，否则 urllib.request.urlopen 访问 HTTPS 站点会报
# CERTIFICATE_VERIFY_FAILED。requests 库内部已自动使用 certifi，不受影响。
_SSL_CTX = ssl.create_default_context(cafile=certifi.where())

# 阿里云 OSS 公开 Region 列表（endpoint 为 public endpoint）。
# 参考 https://help.aliyun.com/zh/oss/user-guide/regions-and-endpoints
# 私有云/专有云部署的 endpoint 不在此列，界面提供"自定义"入口填入。
OSS_REGIONS = [
    ("oss-cn-hangzhou.aliyuncs.com",   "华东1（杭州）"),
    ("oss-cn-shanghai.aliyuncs.com",    "华东2（上海）"),
    ("oss-cn-qingdao.aliyuncs.com",     "华东5（青岛）"),
    ("oss-cn-beijing.aliyuncs.com",     "华北2（北京）"),
    ("oss-cn-zhangjiakou.aliyuncs.com", "华北3（张家口）"),
    ("oss-cn-huhehaote.aliyuncs.com",   "华北5（呼和浩特）"),
    ("oss-cn-shenzhen.aliyuncs.com",    "华南1（深圳）"),
    ("oss-cn-guangzhou.aliyuncs.com",   "华南2（广州）"),
    ("oss-cn-fuzhou.aliyuncs.com",      "华南3（福州）"),
    ("oss-cn-chengdu.aliyuncs.com",    "西南1（成都）"),
    ("oss-cn-hongkong.aliyuncs.com",    "中国香港"),
    ("oss-ap-southeast-1.aliyuncs.com",  "新加坡"),
    ("oss-ap-northeast-1.aliyuncs.com", "日本（东京）"),
    ("oss-ap-southeast-2.aliyuncs.com",  "澳大利亚（悉尼）"),
    ("oss-us-west-1.aliyuncs.com",      "美国（硅谷）"),
    ("oss-us-east-1.aliyuncs.com",      "美国（弗吉尼亚）"),
    ("oss-eu-central-1.aliyuncs.com",   "德国（法兰克福）"),
    ("oss-me-east-1.aliyuncs.com",      "阿联酋（迪拜）"),
]


def region_choices():
    """返回前端下拉可用的 (endpoint, label) 列表副本。"""
    return list(OSS_REGIONS)


# 配置字段与界面名称（缺项提示用）
_CFG_FIELDS = (
    ("access_key_id", "AccessKey ID"),
    ("access_key_secret", "AccessKey Secret"),
    ("bucket", "Bucket"),
    ("endpoint", "Endpoint"),
)

SIGN_EXPIRES_SECONDS = 7200
NOT_CONFIGURED_MSG = "尚未配置 OSS 媒体托管（设置页 → 外部服务）"


def load_oss_config():
    """读取 OSS 配置（实时读快照，便于配置热生效）。"""
    cfg = app_config.load_config()
    return {
        "access_key_id": str(cfg.get("oss_access_key_id", "") or "").strip(),
        "access_key_secret": str(cfg.get("oss_access_key_secret", "") or "").strip(),
        "bucket": str(cfg.get("oss_bucket", "") or "").strip(),
        "endpoint": normalize_endpoint(cfg.get("oss_endpoint", "")),
    }


def missing_fields(cfg):
    """返回缺失项的界面名称列表。"""
    return [label for key, label in _CFG_FIELDS if not cfg.get(key)]


def normalize_endpoint(value):
    """归一 Endpoint：去掉 http(s):// 前缀与尾部斜杠。"""
    text = str(value or "").strip()
    for prefix in ("https://", "http://"):
        if text.lower().startswith(prefix):
            text = text[len(prefix):]
            break
    return text.rstrip("/")


def _auth_bucket(cfg):
    """构造 oss2 Bucket；依赖缺失或参数非法时抛 RuntimeError。"""
    missing = missing_fields(cfg)
    if missing:
        raise RuntimeError(f"{NOT_CONFIGURED_MSG}，缺少：{'、'.join(missing)}。")
    try:
        import oss2
    except Exception as e:
        raise RuntimeError(f"缺少 oss2 依赖，无法使用 OSS 媒体托管：{type(e).__name__}: {e}")
    auth = oss2.Auth(cfg["access_key_id"], cfg["access_key_secret"])
    return oss2.Bucket(auth, cfg["endpoint"], cfg["bucket"])


def _friendly_error(e):
    """把 oss2 / 网络异常转成中文可读原因。"""
    status = getattr(e, "status", None)
    code = (getattr(e, "code", "") or "").lower()
    if status == 403 or code == "accessdenied":
        return ("无权访问该 Bucket（请检查 RAM 子账号权限：需要 oss:GetBucketInfo、"
                "oss:PutObject、oss:DeleteObject 等权限）")
    if status == 404 or code in ("nosuchbucket", "nocontent"):
        return "Bucket 不存在"
    if status == 409 or code == "bucketalreadyexists":
        return "Bucket 名称已被占用，请更换名称"
    text = str(e) or f"{type(e).__name__}"
    return f"OSS 操作失败：{text}"


def _no_such_bucket(e):
    status = getattr(e, "status", None)
    code = (getattr(e, "code", "") or "").lower()
    return status == 404 or code in ("nosuchbucket", "nosuchbucket")


def test_connection(cfg=None):
    """只验证 Endpoint 是否可达：不校验 Bucket 是否存在，也不依赖 AccessKey。

    OSS 会拒绝匿名请求，但只要拿到了 HTTP 状态码（403/400 等）就说明域名解析、
    TLS 握手与网络链路都正常；只有 DNS 失败、连接超时、TLS 错误才算不可达。
    返回 (成功?, 中文提示)。
    """
    cfg = cfg or load_oss_config()
    endpoint = normalize_endpoint(cfg.get("endpoint"))
    if not endpoint:
        return False, "请先填写：Endpoint。"
    url = f"https://{endpoint}/"
    try:
        with urllib.request.urlopen(
                urllib.request.Request(url, method="HEAD"),
                timeout=8, context=_SSL_CTX):
            pass
        return True, f"连接成功（{endpoint} 可达）"
    except urllib.error.HTTPError:
        # 匿名请求被 OSS 拒绝（403 等）恰恰证明 Endpoint 可达
        return True, f"连接成功（{endpoint} 可达）"
    except Exception as e:
        reason = getattr(e, "reason", e)
        text = str(reason)
        low = text.lower()
        if "getaddrinfo" in low or "name or service not known" in low:
            detail = "域名无法解析，请检查 Endpoint 拼写"
        elif isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in low:
            detail = "连接超时，请检查网络或代理设置"
        elif "certificate" in low or "ssl" in low:
            detail = "TLS 证书校验失败，请检查 Endpoint 域名"
        else:
            detail = f"{type(reason).__name__}: {text}"
        return False, f"无法连接 {endpoint}：{detail}"


def create_bucket(cfg=None):
    """只创建 Bucket（私有 ACL + 7 天生命周期）；已存在时直接提示，不做连接测试。

    返回 (成功?, 中文提示, 是否已存在)。
    第三个标志供调用方区分「自动创建已存在 → 静默」和「新建/失败 → 弹提示」。
    """
    cfg = cfg or load_oss_config()
    missing = missing_fields(cfg)
    if missing:
        return False, f"请先填写：{'、'.join(missing)}。", False
    name = cfg["bucket"]
    try:
        import oss2
        from oss2.models import (BucketCreateConfig, BucketLifecycle,
                                 LifecycleExpiration, LifecycleRule)
    except Exception as e:
        return False, f"缺少 oss2 依赖，无法使用 OSS 媒体托管：{type(e).__name__}: {e}", False
    try:
        bucket = _auth_bucket(cfg)
    except RuntimeError as e:
        return False, str(e), False
    # 1. 已存在则无需创建
    try:
        bucket.get_bucket_info()
        return True, f"Bucket「{name}」已存在，无需创建", True
    except Exception as e:
        if not _no_such_bucket(e):
            return False, _friendly_error(e), False
    # 2. 不存在 → 创建（私有 ACL + 标准存储）
    try:
        bucket.create_bucket(
            permission=oss2.BUCKET_ACL_PRIVATE,
            input=BucketCreateConfig(oss2.BUCKET_STORAGE_CLASS_STANDARD),
        )
    except Exception as e:
        status = getattr(e, "status", None)
        if status == 409:
            # 并发或名称被他人刚创建：再探测一次
            try:
                bucket.get_bucket_info()
                return True, f"Bucket「{name}」已存在，无需创建", True
            except Exception as e2:
                return False, _friendly_error(e2), False
        if "already exist" in str(e).lower():
            return True, f"Bucket「{name}」已存在，无需创建", True
        return False, _friendly_error(e), False
    # 3. 配置 7 天生命周期：只清理 audio/、video/ 前缀下的对象，Bucket 本身永久有效
    try:
        rules = [
            LifecycleRule("mediaops-audio-7d", "audio/", "Enabled",
                          expiration=LifecycleExpiration(days=7)),
            LifecycleRule("mediaops-video-7d", "video/", "Enabled",
                          expiration=LifecycleExpiration(days=7)),
        ]
        bucket.put_bucket_lifecycle(BucketLifecycle(rules))
    except Exception as e:
        # 生命周期配置失败不阻塞使用：上传/删除本就走即传即删，7 天规则只是兜底
        return True, f"已创建 Bucket「{name}」（7 天生命周期规则配置失败：{_friendly_error(e)}）", False
    return True, f"已创建 Bucket「{name}」（私有 ACL + 7 天自动清理临时媒体）", False


def _object_key(sid, suffix):
    safe_sid = "".join(ch if ch.isalnum() or ch in "-_." else "_"
                       for ch in str(sid or "shared"))[:40] or "shared"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    rand = "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(6))
    ext = str(suffix or ".wav").lower()
    if not ext.startswith("."):
        ext = "." + ext
    return f"audio/{safe_sid}/{stamp}-{rand}{ext}"


def upload_local(path, sid="", key_prefix=""):
    """上传本地文件并返回 2 小时签名 URL，返回 (url, object_key, 错误)。

    key_prefix 预留：为空时按 audio/<sid>/… 生成对象键；非空时必须是
    以 audio/ 或 video/ 开头的安全前缀，便于后续参考视频等场景复用。
    """
    src = Path(path)
    if not src.is_file():
        return None, None, f"本地文件不存在：{src.name}"
    cfg = load_oss_config()
    try:
        bucket = _auth_bucket(cfg)
    except RuntimeError as e:
        return None, None, str(e)
    prefix = str(key_prefix or "").strip().strip("/")
    if prefix and not (prefix.startswith("audio/") or prefix.startswith("video/")
                       or prefix.startswith("image/")):
        prefix = ""
    if prefix:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        rand = "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(6))
        key = f"{prefix}/{stamp}-{rand}{src.suffix.lower()}"
    else:
        key = _object_key(sid, src.suffix)
    try:
        with open(src, "rb") as fh:
            bucket.put_object(key, fh)
        url = bucket.sign_url("GET", key, SIGN_EXPIRES_SECONDS)
    except Exception as e:
        return None, None, _friendly_error(e)
    if url.lower().startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url, key, None


def delete_object(object_key):
    """删除 OSS 对象，返回 (成功?, 错误文案)。"""
    key = str(object_key or "").strip()
    if not key:
        return True, None
    cfg = load_oss_config()
    try:
        bucket = _auth_bucket(cfg)
    except RuntimeError as e:
        return False, str(e)
    try:
        bucket.delete_object(key)
        return True, None
    except Exception as e:
        if _no_such_bucket(e):
            return True, None
        return False, _friendly_error(e)
