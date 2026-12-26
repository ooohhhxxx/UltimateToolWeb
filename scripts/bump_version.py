# -*- coding: utf-8 -*-
"""版本号一键升级 / 一致性自检（v1.1.22）。

用法：
    python scripts/bump_version.py 1.1.22     # 从 paths.APP_VERSION 读取旧版本并升级所有硬编码版本处
    python scripts/bump_version.py --check    # 仅校验各文件版本是否一致（CI 使用，不改文件）

覆盖位置（前端构建产物与补丁脚本 H 段由 patch_frontend.py 按 APP_VERSION 自动处理，无需在此改）：
    backend/app/paths.py                      APP_VERSION
    backend/app/services/update.py            镜像固定版本 URL（releases/download/vX.Y.Z/）
    scripts/installer.iss                     注释与 MyAppVersion
    backend/tests/test_api.py                 接口返回版本断言
    backend/tests/test_features.py            更新状态版本断言
    backend/tests/test_v115.py / test_v121.py 假清单版本
    tests/ui/probe_ver.js                     版本探针（含转义正则 vX\\.Y\\.Z）
    tests/ui/test_settings.js / probe_tray_app.py / vdesk_upgrade_test.py
说明：README、更新说明、站点页面文案由人工维护；升级后请运行 scripts/patch_frontend.py（build_release.bat 会自动执行）。
"""
from __future__ import annotations

import argparse
import io
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATHS_PY = ROOT / "backend" / "app" / "paths.py"
UPDATE_PY = ROOT / "backend" / "app" / "services" / "update.py"
ISS = ROOT / "scripts" / "installer.iss"
BUNDLE = ROOT / "frontend" / "v1.1.9-dist" / "assets" / "index-DXWJOkhb.js"
TEST_FILES = [
    "backend/tests/test_api.py",
    "backend/tests/test_features.py",
    "backend/tests/test_v115.py",
    "backend/tests/test_v121.py",
    "tests/ui/test_settings.js",
    "tests/ui/probe_tray_app.py",
    "tests/ui/vdesk_upgrade_test.py",
]
PROBE_JS = ROOT / "tests" / "ui" / "probe_ver.js"

VER_RE = re.compile(r"\d+\.\d+\.\d+")


def read(rel_or_path) -> str:
    p = Path(rel_or_path)
    if not p.is_absolute():
        p = ROOT / p
    return io.open(p, encoding="utf-8").read()


def write(rel_or_path, text: str) -> None:
    p = Path(rel_or_path)
    if not p.is_absolute():
        p = ROOT / p
    io.open(p, "w", encoding="utf-8", newline="\n").write(text)


def current_version() -> str:
    m = re.search(r'APP_VERSION\s*=\s*"(\d+\.\d+\.\d+)"', read(PATHS_PY))
    if not m:
        raise SystemExit("无法读取 backend/app/paths.py 的 APP_VERSION")
    return m.group(1)


def _ver_tuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


def check() -> int:
    ver = current_version()
    errors: list[str] = []
    if f'#define MyAppVersion "{ver}"' not in read(ISS):
        errors.append(f"scripts/installer.iss 的 MyAppVersion 不是 {ver}")
    if f"releases/download/v{ver}/UltimateToolWeb-Setup.exe" not in read(UPDATE_PY):
        errors.append(f"backend/app/services/update.py 的固定版本镜像不是 v{ver}")
    if f'桌面版 · v{ver}' not in read(BUNDLE) or f'local_version:"{ver}"' not in read(BUNDLE):
        errors.append(f"前端产物版本字面量不是 {ver}（需先运行 patch_frontend.py）")
    if f"v{ver}" not in read(PROBE_JS):
        errors.append(f"tests/ui/probe_ver.js 版本断言不是 {ver}")
    for rel in TEST_FILES:
        if ver not in read(rel):
            errors.append(f"{rel} 未包含当前版本 {ver}")
    if errors:
        print(f"[FAIL] 版本一致性检查未通过（当前 {ver}）：")
        for e in errors:
            print("  - " + e)
        return 1
    print(f"[OK] 版本一致性检查通过：{ver}（installer / update 镜像 / 前端产物 / UI 断言 / 测试断言）")
    return 0


def bump(new: str) -> int:
    old = current_version()
    if _ver_tuple(new) <= _ver_tuple(old):
        raise SystemExit(f"新版本 {new} 必须大于当前版本 {old}")
    changed: list[str] = []

    s = read(PATHS_PY)
    s2 = s.replace(f'APP_VERSION = "{old}"', f'APP_VERSION = "{new}"')
    assert s2 != s, "paths.py 未找到 APP_VERSION"
    write(PATHS_PY, s2)
    changed.append("backend/app/paths.py")

    s = read(UPDATE_PY)
    s2 = s.replace(f"releases/download/v{old}/", f"releases/download/v{new}/")
    assert s2 != s, "update.py 未找到固定版本镜像 URL"
    write(UPDATE_PY, s2)
    changed.append("backend/app/services/update.py")

    s = read(ISS)
    s2 = s.replace(old, new)
    assert s2 != s, "installer.iss 未找到版本"
    write(ISS, s2)
    changed.append("scripts/installer.iss")

    for rel in TEST_FILES:
        s = read(rel)
        s2 = s.replace(old, new)
        if s2 != s:
            write(rel, s2)
            changed.append(rel)

    s = read(PROBE_JS)
    esc_old = old.replace(".", "\\.")
    s2 = s.replace(f"v{esc_old}", f"v{new.replace('.', chr(92) + '.')}").replace(old, new)
    assert s2 != s, "probe_ver.js 未找到版本断言"
    write(PROBE_JS, s2)
    changed.append("tests/ui/probe_ver.js")

    print(f"[OK] 版本 {old} → {new}，已更新 {len(changed)} 个文件：")
    for c in changed:
        print("  - " + c)
    print("下一步：运行 python scripts/patch_frontend.py（或直接 scripts/build_release.bat）更新前端字面量；README/站点文案/更新说明人工补充。")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="版本号一键升级 / 一致性自检")
    ap.add_argument("version", nargs="?", help="新版本号，如 1.1.22")
    ap.add_argument("--check", action="store_true", help="只校验一致性，不修改文件")
    args = ap.parse_args()
    if args.check:
        return check()
    if not args.version or not VER_RE.fullmatch(args.version):
        ap.error("请提供形如 1.1.22 的新版本号，或使用 --check")
    return bump(args.version)


if __name__ == "__main__":
    sys.exit(main())
