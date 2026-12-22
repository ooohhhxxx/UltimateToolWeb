# -*- coding: utf-8 -*-
"""敏感字段加密（DPAPI / 回退）与连接记录落盘加密、旧明文迁移测试。"""
from __future__ import annotations


def test_secret_roundtrip_and_legacy():
    from app import secret

    for v in ("test123", "", "p@ss 中文 空格", "a" * 200):
        enc = secret.encrypt(v)
        assert secret.decrypt(enc) == v
        if v:
            assert secret.is_protected(enc) and enc != v
            assert secret.encrypt(enc) == enc  # 幂等
    assert secret.encrypt("") == "" and secret.decrypt("") == ""
    assert secret.decrypt("plain-old-password") == "plain-old-password"
    assert not secret.is_protected("plain-old-password")


def test_records_encrypted_at_rest_and_migrated(client):
    from app import secret, store
    from app.routers import records as records_router

    r = client.post("/api/records", json={"host": "10.0.0.5", "port": 22, "username": "admin",
                                          "password": "secret", "key_passphrase": "pp", "label": "x"}).json()
    assert r["record"]["has_password"] is True and r["record"]["has_passphrase"] is True
    assert "password" not in r["record"] and "key_passphrase" not in r["record"]

    raw = store.records()[0]
    assert secret.is_protected(raw["password"]) and raw["password"] != "secret"
    assert secret.decrypt(raw["password"]) == "secret"
    assert secret.is_protected(raw["key_passphrase"]) and secret.decrypt(raw["key_passphrase"]) == "pp"

    # 更新其他字段且不传密码 → 旧密码保留且仍为密文
    r2 = client.post("/api/records", json={"host": "10.0.0.5", "port": 22, "username": "admin",
                                           "label": "y"}).json()
    raw = store.records()[0]
    assert r2["record"]["has_password"] is True and secret.decrypt(raw["password"]) == "secret"

    # 清空密码
    client.post("/api/records", json={"host": "10.0.0.5", "port": 22, "username": "admin",
                                      "clear_password": True, "clear_passphrase": True})
    raw = store.records()[0]
    assert raw["password"] == "" and raw["key_passphrase"] == ""
    assert client.get("/api/records").json()["records"][0]["has_password"] is False

    # 旧版本明文记录 → 迁移函数就地加密
    store.save_records([{"id": "legacy1", "host": "10.0.0.7", "port": 22, "username": "root",
                         "encoding": "UTF-8", "label": "旧记录", "key_path": "",
                         "password": "old-plain", "key_passphrase": "old-pp"}])
    changed = records_router._migrate_records()
    assert changed == 2
    raw = store.records()[0]
    assert raw["password"] != "old-plain" and secret.is_protected(raw["password"])
    assert secret.decrypt(raw["password"]) == "old-plain"
    assert secret.decrypt(raw["key_passphrase"]) == "old-pp"
    assert records_router._migrate_records() == 0  # 再跑幂等

    # 导出/备份仍不含密码字段
    exported = client.get("/api/records/export").json()["records"][0]
    assert "password" not in exported and "key_passphrase" not in exported and exported["has_password"] is True
