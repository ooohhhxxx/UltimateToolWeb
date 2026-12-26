# -*- coding: utf-8 -*-
"""v1.1.22 能力测试：更新清单 Ed25519 签名 / 客户端严格验签 / 签名工具脚本。"""
from __future__ import annotations

import copy
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.services import update as update_mod
from app.services import update_sig
from sig_helpers import TEST_PEM, TEST_PUB_B64, signed_manifest

ROOT = Path(__file__).resolve().parents[2]
SIGN_SCRIPT = ROOT / "scripts" / "sign_version.py"

BASE = {
    "version": "9.9.9", "date": "2027-01-01", "name": "调试工具", "file": "UltimateToolWeb-Setup.exe",
    "url": "https://gitee.com/ooohhhxxx/tool-site-mirror/releases/download/latest/UltimateToolWeb-Setup.exe",
    "size": 12345, "sha256": "a" * 64,
    "mirrors": [{"name": "m1", "url": "https://example.invalid/m1.exe"},
                {"name": "m2", "url": "https://example.invalid/m2.exe"}],
    "notes": "测试版本说明",
}


def _wait_update(client, timeout=6.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = client.get("/api/update/status").json()
        if st["state"] != "checking":
            return st
        time.sleep(0.02)
    raise AssertionError("更新检查超时")


# ---------------- 签名 / 验签基础 ----------------
def test_sign_verify_roundtrip_and_input_not_mutated():
    src = copy.deepcopy(BASE)
    signed = update_sig.sign_manifest(src, TEST_PEM)
    assert src == BASE and "sig" not in src and "alg" not in src  # 不修改入参
    assert signed["alg"] == "ed25519" and len(update_sig.base64.b64decode(signed["sig"])) == 64
    update_sig.verify_manifest(signed, TEST_PUB_B64)  # 不抛异常即通过
    # 已带旧签名的对象再签：会先剔除旧 sig 再签，结果仍可验
    stale = dict(signed, sig="AAAA")
    resigned = update_sig.sign_manifest(stale, TEST_PEM)
    update_sig.verify_manifest(resigned, TEST_PUB_B64)
    # 规范化载荷与字段顺序无关
    reordered = {k: signed[k] for k in reversed(list(signed.keys()))}
    assert update_sig.canonical_payload(reordered) == update_sig.canonical_payload(signed)


def test_tamper_any_field_breaks_signature():
    signed = signed_manifest(BASE)
    assert signed["version"] == "9.9.9" and signed["alg"] == "ed25519"
    mutations = {
        "version": lambda m: m.__setitem__("version", "9.9.10"),
        "size": lambda m: m.__setitem__("size", m["size"] + 1),
        "sha256": lambda m: m.__setitem__("sha256", "b" + m["sha256"][1:]),
        "date": lambda m: m.__setitem__("date", "2027-01-02"),
        "notes": lambda m: m.__setitem__("notes", "被篡改的说明"),
        "url": lambda m: m.__setitem__("url", "https://evil.invalid/Setup.exe"),
        "mirrors": lambda m: m["mirrors"].append({"name": "evil", "url": "https://evil.invalid/x.exe"}),
        "add_field": lambda m: m.__setitem__("extra", 1),
        "drop_field": lambda m: m.pop("notes"),
    }
    for name, fn in mutations.items():
        bad = copy.deepcopy(signed)
        fn(bad)
        with pytest.raises(ValueError) as ei:
            update_sig.verify_manifest(bad, TEST_PUB_B64)
        assert "签名校验不通过" in str(ei.value), name
    # 篡改算法字段：直接按「算法不受支持」拒绝
    bad_alg = copy.deepcopy(signed)
    bad_alg["alg"] = "none"
    with pytest.raises(ValueError, match="未签名或签名算法不受支持"):
        update_sig.verify_manifest(bad_alg, TEST_PUB_B64)


def test_unsigned_and_malformed_manifests_rejected():
    with pytest.raises(ValueError, match="未签名或签名算法不受支持"):
        update_sig.verify_manifest({"version": "9.9.9"}, TEST_PUB_B64)
    with pytest.raises(ValueError, match="缺少签名"):
        update_sig.verify_manifest({"version": "9.9.9", "alg": "ed25519"}, TEST_PUB_B64)
    with pytest.raises(ValueError, match="缺少签名"):
        update_sig.verify_manifest({"version": "9.9.9", "alg": "ED25519", "sig": "   "}, TEST_PUB_B64)
    signed = signed_manifest(BASE)
    with pytest.raises(ValueError, match="编码不正确"):
        update_sig.verify_manifest(dict(signed, sig="!!!not-base64!!!"), TEST_PUB_B64)
    with pytest.raises(ValueError, match="长度不正确"):
        update_sig.verify_manifest(dict(signed, sig=update_sig.base64.b64encode(b"short").decode()), TEST_PUB_B64)
    with pytest.raises(ValueError, match="长度不正确"):
        update_sig.verify_manifest(signed, "AAAA")
    with pytest.raises(ValueError, match="编码不正确"):
        update_sig.verify_manifest(signed, "not*base64")
    with pytest.raises(ValueError, match="不是 JSON 对象"):
        update_sig.verify_manifest(["not", "a", "dict"], TEST_PUB_B64)  # type: ignore[arg-type]
    # 另一把密钥签的清单：用测试公钥验证不通过，用它自己的公钥则通过
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    other_pem = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    other_signed = update_sig.sign_manifest(BASE, other_pem)
    other_pub = update_sig.public_key_b64(other_pem)
    assert other_pub != TEST_PUB_B64
    update_sig.verify_manifest(other_signed, other_pub)
    with pytest.raises(ValueError, match="签名校验不通过"):
        update_sig.verify_manifest(other_signed, TEST_PUB_B64)


def test_verify_manifest_wrapper_and_embedded_pubkey(monkeypatch):
    import base64

    raw = base64.b64decode(update_mod.MANIFEST_PUBKEY_B64, validate=True)
    assert len(raw) == 32, "内置公钥必须是 32 字节 Ed25519 公钥"
    signed = signed_manifest(BASE)
    # 用内置（真实发布）公钥验测试密钥签的清单 → 必然失败，且错误带统一前缀
    with pytest.raises(ValueError) as ei:
        update_mod._verify_manifest(signed)
    assert str(ei.value).startswith("清单签名校验失败：")
    monkeypatch.setattr(update_mod, "MANIFEST_PUBKEY_B64", TEST_PUB_B64)
    update_mod._verify_manifest(signed)  # 换成测试公钥后通过
    with pytest.raises(ValueError, match="清单签名校验失败：清单未签名"):
        update_mod._verify_manifest({"version": "9.9.9"})


def test_embedded_pubkey_matches_local_release_key_if_present():
    """发布机上 .keys/update_ed25519.key 存在时，确认内嵌公钥与其匹配（防止换密钥后漏改常量）。"""
    key = ROOT / ".keys" / "update_ed25519.key"
    if not key.exists():
        pytest.skip("发布机私钥不存在（CI/其他环境跳过）")
    assert update_sig.public_key_b64(key.read_bytes()) == update_mod.MANIFEST_PUBKEY_B64


# ---------------- 更新检查流程 ----------------
def test_check_skips_tampered_feed_and_falls_back_to_good_one(client, monkeypatch):
    monkeypatch.setattr(update_mod, "manager", update_mod.UpdateManager())
    monkeypatch.setattr(update_mod, "MANIFEST_PUBKEY_B64", TEST_PUB_B64)
    mgr = update_mod.manager
    monkeypatch.setattr(mgr, "feeds", lambda: ["http://a/version.json", "http://b/version.json"])
    good = signed_manifest({**BASE, "version": "1.1.22", "notes": "good", "mirrors": ["http://m"]})
    bad = copy.deepcopy(good)
    bad["sha256"] = "c" * 64  # 签名后篡改哈希
    calls = []

    def fake(url, timeout=8.0):
        calls.append(url)
        if url.startswith("http://a"):
            return bad
        return good

    monkeypatch.setattr(update_mod, "_fetch_json", fake)
    client.post("/api/update/check", json={})
    st = _wait_update(client)
    assert st["state"] == "uptodate" and st["latest_version"] == "1.1.22" and st["notes"] == "good"
    assert "http://b/version.json" in calls
    # 坏源不会被记住为可用源；偏好应指向通过验签的源
    assert update_mod.store.preference(update_mod.FEED_PREF_KEY) == "http://b/version.json"


def test_check_rejects_unsigned_or_all_bad_feeds(client, monkeypatch):
    monkeypatch.setattr(update_mod, "manager", update_mod.UpdateManager())
    monkeypatch.setattr(update_mod, "MANIFEST_PUBKEY_B64", TEST_PUB_B64)
    mgr = update_mod.manager
    monkeypatch.setattr(mgr, "feeds", lambda: ["http://a/version.json", "http://b/version.json"])
    unsigned = {**BASE, "version": "1.1.22", "mirrors": ["http://m"]}
    monkeypatch.setattr(update_mod, "_fetch_json", lambda url, timeout=8.0: copy.deepcopy(unsigned))
    client.post("/api/update/check", json={})
    st = _wait_update(client)
    assert st["state"] == "error" and "检查更新失败" in st["message"]
    # v1.1.22 起签名问题与网络故障分类提示：不再出现误导性的「可稍后重试」
    assert "清单签名校验未通过" in st["message"] and "未签名" in st["message"] and "可稍后重试" not in st["message"]
    assert update_mod.store.preference(update_mod.FEED_PREF_KEY) in ("", None)

    # 两源都是「签名有效但版本字段被换」→ 同样全部失败
    signed = signed_manifest(unsigned)
    tampered = dict(signed, version="9.9.9")
    monkeypatch.setattr(update_mod, "_fetch_json", lambda url, timeout=8.0: copy.deepcopy(tampered))
    client.post("/api/update/check", json={})
    st = _wait_update(client)
    assert st["state"] == "error" and "清单签名校验未通过" in st["message"]


# ---------------- 签名工具脚本 ----------------
def test_sign_version_cli_roundtrip(tmp_path):
    manifest_path = tmp_path / "version.json"
    key_path = tmp_path / "update_ed25519.key"
    key_path.write_bytes(TEST_PEM)
    manifest_path.write_text(json.dumps({**BASE, "version": "1.1.22"}, ensure_ascii=False, indent=2), encoding="utf-8")

    r = subprocess.run([sys.executable, str(SIGN_SCRIPT), str(manifest_path), "--key", str(key_path)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 0, r.stdout + r.stderr
    signed = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert signed["alg"] == "ed25519" and signed["sig"]
    update_sig.verify_manifest(signed, TEST_PUB_B64)

    # --verify-only 用测试公钥校验通过
    r = subprocess.run([sys.executable, str(SIGN_SCRIPT), str(manifest_path), "--verify-only",
                        "--pubkey", TEST_PUB_B64], capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 0 and "验签通过" in r.stdout, r.stdout + r.stderr
    # 篡改后校验失败
    signed["notes"] = "tampered"
    manifest_path.write_text(json.dumps(signed, ensure_ascii=False, indent=2), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SIGN_SCRIPT), str(manifest_path), "--verify-only",
                        "--pubkey", TEST_PUB_B64], capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 1 and "签名校验不通过" in r.stdout, r.stdout + r.stderr

    # 缺字段 / 私钥不存在 → 退出码 1
    bad_path = tmp_path / "bad.json"
    bad_path.write_text(json.dumps({"version": "1.1.22"}), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SIGN_SCRIPT), str(bad_path), "--key", str(key_path)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 1 and "缺少字段" in r.stdout
    r = subprocess.run([sys.executable, str(SIGN_SCRIPT), str(manifest_path), "--key", str(tmp_path / "nope.key")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 1 and "私钥不存在" in r.stdout
