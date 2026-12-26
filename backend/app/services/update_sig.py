# -*- coding: utf-8 -*-
"""更新清单签名与验签（Ed25519，v1.1.21）。

清单 ``version.json`` 增加 ``"alg": "ed25519"`` 与 ``"sig": "<base64>"``。
签名载荷为去掉 ``sig`` 字段后的规范化 JSON（字段名排序、无多余空白、UTF-8）::

    json.dumps({k: v for k, v in manifest.items() if k != "sig"},
               sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

签名覆盖 version / date / size / sha256 / mirrors / notes / alg 等全部字段——
篡改版本号、哈希、下载地址或说明都会导致验签失败。客户端内嵌公钥（见 update.MANIFEST_PUBKEY_B64），
私钥只保存在发布机本地 ``.keys/update_ed25519.key``（不入库、不进安装包）。
"""
from __future__ import annotations

import base64
import binascii
import json

ALG = "ed25519"
SIG_FIELD = "sig"


def canonical_payload(manifest: dict) -> bytes:
    """返回待签名字节（去掉 sig 字段后的规范化 JSON）。"""
    if not isinstance(manifest, dict):
        raise ValueError("清单格式不正确")
    body = {k: v for k, v in manifest.items() if k != SIG_FIELD}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def verify_manifest(manifest: dict, pubkey_b64: str) -> None:
    """校验清单签名。

    Args:
        manifest: 解析后的 version.json 对象。
        pubkey_b64: 内置公钥的 base64（raw 32 字节）。

    Raises:
        ValueError: 未签名、算法不支持、编码/长度不正确或验签不通过。
    """
    if not isinstance(manifest, dict):
        raise ValueError("清单不是 JSON 对象")
    if str(manifest.get("alg") or "").strip().lower() != ALG:
        raise ValueError("清单未签名或签名算法不受支持")
    sig_b64 = manifest.get(SIG_FIELD)
    if not isinstance(sig_b64, str) or not sig_b64.strip():
        raise ValueError("清单缺少签名")
    try:
        pub = base64.b64decode(str(pubkey_b64 or "").strip(), validate=True)
        sig = base64.b64decode(sig_b64.strip(), validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("清单签名编码不正确") from None
    if len(pub) != 32 or len(sig) != 64:
        raise ValueError("清单签名长度不正确")
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        Ed25519PublicKey.from_public_bytes(pub).verify(sig, canonical_payload(manifest))
    except InvalidSignature:
        raise ValueError("清单签名校验不通过") from None
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"清单签名校验失败：{e}") from None


def verify_manifest_any(manifest: dict, pubkeys_b64) -> None:
    """依次用多把公钥验签（v1.1.22，公钥轮换预留）：任意一把通过即成功，全部失败抛最后一条错误。"""
    keys = [str(k).strip() for k in (pubkeys_b64 or []) if str(k or "").strip()]
    if not keys:
        raise ValueError("未配置更新清单签名公钥")
    last: ValueError | None = None
    for key in keys:
        try:
            verify_manifest(manifest, key)
            return
        except ValueError as e:
            last = e
    raise ValueError(str(last) if last else "清单签名校验失败")


def sign_manifest(manifest: dict, priv_pem: bytes, password: bytes | None = None) -> dict:
    """对清单签名，返回写入 alg/sig 后的新对象（不修改入参）。

    Args:
        priv_pem: PKCS8 PEM 私钥内容；可为口令加密 PEM（此时需提供 password）。
        password: 解密私钥的口令（bytes），明文私钥传 None。
    """
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    try:
        key = serialization.load_pem_private_key(priv_pem, password=password)
    except TypeError as e:
        raise ValueError("私钥已加密，需要提供口令") from e
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"私钥无法读取：{e}") from None
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("私钥不是 Ed25519 密钥")
    out = {k: v for k, v in manifest.items() if k != SIG_FIELD}
    out["alg"] = ALG
    out[SIG_FIELD] = base64.b64encode(key.sign(canonical_payload(out))).decode("ascii")
    return out


def public_key_b64(priv_pem: bytes, password: bytes | None = None) -> str:
    """由私钥推导 raw 32 字节公钥的 base64（用于把公钥写入客户端常量）。"""
    from cryptography.hazmat.primitives import serialization

    key = serialization.load_pem_private_key(priv_pem, password=password)
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")
