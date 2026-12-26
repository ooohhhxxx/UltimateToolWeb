# -*- coding: utf-8 -*-
"""更新清单签名工具（Ed25519，v1.1.21）。

用法：
    python scripts/sign_version.py version.json                    # 用 .keys/update_ed25519.key 签名并写回
    python scripts/sign_version.py version.json --verify-only      # 用客户端内嵌公钥校验签名
    python scripts/sign_version.py version.json --key D:/keys/k.key --verify-only

发布步骤：更新 version.json 的 version/date/size/sha256/mirrors/notes 后，对每个副本（主站、Gitee 镜像）
分别执行一次签名；发布后再用 --verify-only 校验线上清单，确认与客户端内置公钥匹配。
退出码：0 成功；1 失败（校验不通过/字段缺失/私钥不存在）。
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.services import update_sig  # noqa: E402
from app.services.update import MANIFEST_PUBKEY_B64  # noqa: E402

DEFAULT_KEY = ROOT / ".keys" / "update_ed25519.key"
REQUIRED = ("version", "size", "sha256")


def main() -> int:
    ap = argparse.ArgumentParser(description="对 version.json 进行 Ed25519 签名 / 校验")
    ap.add_argument("manifest", help="version.json 路径（可多个）", nargs="+")
    ap.add_argument("--key", default=str(DEFAULT_KEY), help="Ed25519 私钥（PKCS8 PEM）")
    ap.add_argument("--verify-only", action="store_true", help="只校验不签名（默认用客户端内置公钥）")
    ap.add_argument("--pubkey", default=MANIFEST_PUBKEY_B64, help="--verify-only 使用的公钥 base64（默认内置公钥）")
    args = ap.parse_args()

    rc = 0
    for path_str in args.manifest:
        path = Path(path_str)
        try:
            manifest = json.loads(io.open(path, encoding="utf-8").read())
        except Exception as e:  # noqa: BLE001
            print(f"[FAIL] {path}: 读取/解析失败：{e}")
            rc = 1
            continue
        if args.verify_only:
            try:
                update_sig.verify_manifest(manifest, args.pubkey)
                print(f"[OK]   {path}: 验签通过（v{manifest.get('version')}，公钥 {args.pubkey[:8]}…）")
            except ValueError as e:
                print(f"[FAIL] {path}: {e}")
                rc = 1
            continue
        missing = [k for k in REQUIRED if not manifest.get(k)]
        if missing:
            print(f"[FAIL] {path}: 缺少字段 {', '.join(missing)}")
            rc = 1
            continue
        key_path = Path(args.key)
        if not key_path.exists():
            print(f"[FAIL] 私钥不存在：{key_path}")
            rc = 1
            continue
        # 写回前自检，避免把坏签名写进清单（用内置公钥校验，测试可用 --key 以外的临时密钥场景）
        try:
            signed = update_sig.sign_manifest(manifest, key_path.read_bytes())
            update_sig.verify_manifest(signed, update_sig.public_key_b64(key_path.read_bytes()))
        except Exception as e:  # noqa: BLE001
            print(f"[FAIL] {path}: 签名失败：{e}")
            rc = 1
            continue
        io.open(path, "w", encoding="utf-8", newline="\n").write(json.dumps(signed, ensure_ascii=False, indent=2) + "\n")
        print(f"[OK]   {path}: 已签名（v{signed.get('version')}，sig {signed['sig'][:16]}…）")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
