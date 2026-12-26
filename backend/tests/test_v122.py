# -*- coding: utf-8 -*-
"""v1.1.22 能力测试：导出脱敏计数、多公钥轮换、更新错误文案分类、加密私钥签名、版本工具、场景模块拆分。"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.paths import APP_VERSION
from app.services import scenario_engine, scenario_rules, update as update_mod, update_sig
from app.services import scenario as scenario_mod
from app.services.scenario import ScenarioManager
from sig_helpers import TEST_PEM, TEST_PUB_B64, signed_manifest

ROOT = Path(__file__).resolve().parents[2]
BUMP_SCRIPT = ROOT / "scripts" / "bump_version.py"
SIGN_SCRIPT = ROOT / "scripts" / "sign_version.py"


def _wait_update(client, timeout=6.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = client.get("/api/update/status").json()
        if st["state"] != "checking":
            return st
        time.sleep(0.02)
    raise AssertionError("更新检查超时")


def _keypair():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    pem = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return pem, update_sig.public_key_b64(pem)


# ---------------- 导出脱敏计数 ----------------
def test_export_reports_scrubbed_count_and_keeps_original(client):
    body = {
        "name": "计数校验",
        "steps": [
            {"name": "鉴权接口", "type": "http_request", "params": {
                "url": "http://127.0.0.1:9/x", "method": "POST",
                "headers": {"Authorization": "Bearer T", "Cookie": "sid=1", "X-Trace": "keep"}}},
            {"name": "等待", "type": "wait", "params": {"ms": 1}},
        ],
        "dataset": [{"host": "h1", "password": "pw", "token": "tk", "keep": "v"}],
    }
    saved = client.post("/api/scenario/save", json=body).json()
    pkg = client.get(f"/api/scenario/{saved['id']}/export").json()
    # Authorization + Cookie + password + token = 4
    assert pkg["secrets_scrubbed"] == 4 and pkg["secrets_removed"] is True
    assert pkg["steps"][0]["params"]["headers"] == {"Authorization": "", "Cookie": "", "X-Trace": "keep"}
    assert pkg["dataset"] == [{"host": "h1", "password": "", "token": "", "keep": "v"}]
    # 再次导出：原场景未被改动，计数稳定
    pkg2 = client.get(f"/api/scenario/{saved['id']}/export").json()
    assert pkg2["secrets_scrubbed"] == 4
    stored = client.get(f"/api/scenario/{saved['id']}").json()
    assert stored["steps"][0]["params"]["headers"]["Authorization"] == "Bearer T"
    # 无敏感字段：0 项且 removed=False；导入脱敏包后再导出不会再清（计数 0）
    clean = client.post("/api/scenario/save", json={"name": "干净场景", "steps": [{"type": "wait", "params": {"ms": 1}}]}).json()
    pkgc = client.get(f"/api/scenario/{clean['id']}/export").json()
    assert pkgc["secrets_scrubbed"] == 0 and pkgc["secrets_removed"] is False
    imp = client.post("/api/scenario/import", json={"data": pkg, "policy": "rename"}).json()
    round_pkg = client.get(f"/api/scenario/{imp['items'][0]['id']}/export").json()
    assert round_pkg["secrets_scrubbed"] == 0 and round_pkg["secrets_removed"] is False


# ---------------- 多公钥轮换 ----------------
def test_verify_manifest_any_and_update_multikey_rotation(monkeypatch):
    pem_a, pub_a = _keypair()
    pem_b, pub_b = _keypair()
    pem_c, _pub_c = _keypair()
    m = {"version": APP_VERSION, "size": 1, "sha256": "a" * 64, "notes": "x", "mirrors": ["http://m"]}
    signed_a = update_sig.sign_manifest(m, pem_a)
    signed_b = update_sig.sign_manifest(m, pem_b)
    signed_c = update_sig.sign_manifest(m, pem_c)
    assert pub_a != pub_b and TEST_PUB_B64 not in (pub_a, pub_b)

    update_sig.verify_manifest_any(signed_b, [pub_a, pub_b])       # 第二把公钥通过
    update_sig.verify_manifest_any(signed_a, [pub_a, pub_b])
    with pytest.raises(ValueError, match="签名校验不通过"):
        update_sig.verify_manifest_any(signed_c, [pub_a, pub_b])
    with pytest.raises(ValueError, match="未配置更新清单签名公钥"):
        update_sig.verify_manifest_any(signed_a, [])
    with pytest.raises(ValueError, match="未配置更新清单签名公钥"):
        update_sig.verify_manifest_any(signed_a, ["  ", None])

    # update._verify_manifest：主公钥 + 额外轮换公钥列表合并生效
    monkeypatch.setattr(update_mod, "MANIFEST_PUBKEY_B64", pub_a)
    monkeypatch.setattr(update_mod, "MANIFEST_PUBKEYS_B64", [pub_b])
    update_mod._verify_manifest(signed_a)
    update_mod._verify_manifest(signed_b)
    with pytest.raises(ValueError, match="清单签名校验失败：.*签名校验不通过"):
        update_mod._verify_manifest(signed_c)


def test_update_check_accepts_manifest_signed_by_rotation_key(client, monkeypatch):
    pem_a, pub_a = _keypair()
    pem_b, pub_b = _keypair()
    manifest = signed_manifest({"version": APP_VERSION, "notes": "rotated", "size": 1, "sha256": "b" * 64,
                                "mirrors": ["http://m"]})
    # 用轮换密钥 B 重签：先去掉测试密钥 A 的签名，再用 B 签
    raw = {k: v for k, v in manifest.items() if k not in ("sig", "alg")}
    manifest_b = update_sig.sign_manifest(raw, pem_b)

    monkeypatch.setattr(update_mod, "manager", update_mod.UpdateManager())
    monkeypatch.setattr(update_mod, "MANIFEST_PUBKEY_B64", pub_a)
    monkeypatch.setattr(update_mod, "MANIFEST_PUBKEYS_B64", [pub_b])
    mgr = update_mod.manager
    monkeypatch.setattr(mgr, "feeds", lambda: ["http://rot/version.json"])
    monkeypatch.setattr(update_mod, "_fetch_json", lambda url, timeout=8.0: dict(manifest_b))
    client.post("/api/update/check", json={})
    st = _wait_update(client)
    assert st["state"] == "uptodate" and st["latest_version"] == APP_VERSION and st["notes"] == "rotated"


# ---------------- 更新错误文案分类 ----------------
def test_update_error_messages_distinguish_signature_and_network(client, monkeypatch):
    monkeypatch.setattr(update_mod, "MANIFEST_PUBKEY_B64", TEST_PUB_B64)
    unsigned = {"version": APP_VERSION, "notes": "x", "size": 1, "sha256": "c" * 64, "mirrors": ["http://m"]}

    # 全部源都是签名问题：明确拒绝且不提示「可稍后重试」
    monkeypatch.setattr(update_mod, "manager", update_mod.UpdateManager())
    mgr = update_mod.manager
    monkeypatch.setattr(mgr, "feeds", lambda: ["http://a", "http://b"])
    monkeypatch.setattr(update_mod, "_fetch_json", lambda url, timeout=8.0: dict(unsigned))
    client.post("/api/update/check", json={})
    st = _wait_update(client)
    assert st["state"] == "error" and "清单签名校验未通过" in st["message"] and "可稍后重试" not in st["message"]

    # 混合：一个源签名不通过、另一个源网络不可达 → 明确说明「部分校验未通过 + 其余不可达」
    def mixed(url, timeout=8.0):
        if url == "http://a":
            raise RuntimeError("network unreachable")
        return dict(unsigned)

    monkeypatch.setattr(update_mod, "_fetch_json", mixed)
    client.post("/api/update/check", json={})
    st = _wait_update(client)
    assert st["state"] == "error"
    assert "部分更新源清单签名校验未通过" in st["message"] and "network unreachable" in st["message"]

    # 纯网络故障：保留原提示（含可稍后重试）
    def boom(url, timeout=8.0):
        raise RuntimeError("dns fail")

    monkeypatch.setattr(update_mod, "_fetch_json", boom)
    client.post("/api/update/check", json={})
    st = _wait_update(client)
    assert st["state"] == "error" and "dns fail" in st["message"] and "可稍后重试" in st["message"]


# ---------------- 加密私钥签名 ----------------
def test_sign_with_encrypted_private_key_and_cli(tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    pw = "s3cret-pass"
    key = Ed25519PrivateKey.generate()
    enc_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.BestAvailableEncryption(pw.encode()))
    assert b"ENCRYPTED" in enc_pem
    pub = update_sig.public_key_b64(enc_pem, password=pw.encode())
    assert pub == update_sig.public_key_b64(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))

    manifest = {"version": "9.9.9", "date": "2027-01-01", "size": 123, "sha256": "d" * 64,
                "url": "https://example.invalid/x.exe", "mirrors": [], "notes": "enc"}
    signed = update_sig.sign_manifest(manifest, enc_pem, password=pw.encode())
    update_sig.verify_manifest(signed, pub)
    with pytest.raises(ValueError, match="私钥已加密，需要提供口令"):
        update_sig.sign_manifest(manifest, enc_pem)
    with pytest.raises(ValueError, match="口令|password|decrypt|Invalid|bad"):
        update_sig.sign_manifest(manifest, enc_pem, password=b"wrong")

    # CLI：环境变量提供口令
    mf = tmp_path / "version.json"
    kf = tmp_path / "enc.key"
    kf.write_bytes(enc_pem)
    mf.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    base_env = dict(os.environ)
    base_env.pop("UTW_SIGN_PASSPHRASE", None)
    env = dict(base_env, UTW_SIGN_PASSPHRASE=pw)
    r = subprocess.run([sys.executable, str(SIGN_SCRIPT), str(mf), "--key", str(kf)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    signed_file = json.loads(mf.read_text(encoding="utf-8"))
    update_sig.verify_manifest(signed_file, pub)
    r = subprocess.run([sys.executable, str(SIGN_SCRIPT), str(mf), "--verify-only", "--pubkey", pub],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=base_env, stdin=subprocess.DEVNULL)
    assert r.returncode == 0 and "验签通过" in r.stdout, r.stdout + r.stderr
    # 无口令且非交互终端：明确报错退出（不会卡住等输入）
    mf.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SIGN_SCRIPT), str(mf), "--key", str(kf)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=base_env, stdin=subprocess.DEVNULL)
    assert r.returncode == 1 and "口令" in r.stdout, r.stdout + r.stderr


# ---------------- 版本工具 ----------------
def test_bump_version_check_and_guard(tmp_path):
    r = subprocess.run([sys.executable, str(BUMP_SCRIPT), "--check"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 0 and "版本一致性检查通过" in r.stdout and APP_VERSION in r.stdout, r.stdout + r.stderr
    # 低于/等于当前版本：拒绝升级
    r = subprocess.run([sys.executable, str(BUMP_SCRIPT), "0.0.1"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode != 0 and "必须大于当前版本" in (r.stdout + r.stderr)
    # 非法版本号
    r = subprocess.run([sys.executable, str(BUMP_SCRIPT), "vnext"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode != 0


# ---------------- 场景模块拆分 ----------------
def test_scenario_split_modules_reexports_and_sizes():
    # 门面同时具备两套混入方法
    for name in ["types", "status", "run", "stop", "runs", "run_detail", "report",
                 "list_scenarios", "get_scenario", "save_scenario", "delete_scenario",
                 "export_scenario", "import_scenarios"]:
        assert callable(getattr(ScenarioManager, name)), name
    assert issubclass(ScenarioManager, scenario_engine.EngineMixin)
    # 规则/执行分离且语义同一
    assert scenario_mod.check_expect is scenario_rules.check_expect
    assert scenario_mod._norm_step is scenario_rules._norm_step
    assert scenario_mod._norm_dataset is scenario_rules._norm_dataset
    assert scenario_mod._scrub_secrets is scenario_rules._scrub_secrets
    assert scenario_mod.StepError is scenario_engine.StepError
    assert scenario_mod.MAX_EXECUTIONS == 500 and scenario_mod.SCHEMA_ID == "utw.scenario/1"
    assert scenario_engine.check_expect is scenario_rules.check_expect
    # 模块体积受控（拆分目的）
    base = ROOT / "backend" / "app" / "services"
    counts = {n: len((base / n).read_text(encoding="utf-8").splitlines())
              for n in ["scenario.py", "scenario_rules.py", "scenario_engine.py"]}
    assert counts["scenario.py"] < 350, counts
    assert counts["scenario_rules.py"] < 360, counts
    assert counts["scenario_engine.py"] < 620, counts
