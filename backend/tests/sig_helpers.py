# -*- coding: utf-8 -*-
"""测试用更新清单签名辅助：生成临时 Ed25519 测试密钥，按需给假清单签名。

测试密钥每次进程启动随机生成，与发布机真实私钥（.keys/，不入库）完全无关。
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from app.services import update_sig  # noqa: E402

_TEST_KEY = Ed25519PrivateKey.generate()
TEST_PEM = _TEST_KEY.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
)
TEST_PUB_B64 = update_sig.public_key_b64(TEST_PEM)


def signed_manifest(manifest: dict) -> dict:
    """返回带 alg/sig 的副本（测试公钥可验签）。"""
    return update_sig.sign_manifest(manifest, TEST_PEM)
