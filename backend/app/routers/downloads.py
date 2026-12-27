# -*- coding: utf-8 -*-
"""下载保存与系统对话框接口（v1.1.24）。

- POST /api/download/save   通用：把前端 Blob（SFTP 打包下载等）按 downloadDir / 另存为对话框落盘
- POST /api/dialog/pick-folder  设置页「选择…」：系统文件夹选择对话框
"""
from __future__ import annotations

import asyncio
import os
from urllib.parse import unquote

from fastapi import APIRouter, Request

from app.contract import ApiError
from app.routers.common import read_body
from app.services import downloads, filedlg

router = APIRouter()


@router.post("/api/download/save")
async def download_save(request: Request):
    """请求体为文件二进制；文件名通过 ``X-Filename``（URI 编码，ASCII 安全）传入。

    返回：
      - 已保存：``{"ok": true, "saved": true, "path", "name", "dir", "size", "auto_dir"}``
      - 用户取消另存为：``{"ok": true, "canceled": true, "name"}``
      - 无对话框环境（非 Windows 等）：``{"ok": true, "fallback": true, "name"}``，前端回退浏览器下载
    """
    raw = request.headers.get("x-filename") or "download.bin"
    try:
        name = unquote(raw)
    except Exception:
        name = raw
    try:
        plan = await asyncio.to_thread(downloads.prepare_target, name, "保存下载文件")
    except ApiError:
        raise
    if plan.get("fallback"):
        return {"ok": True, "fallback": True, "name": plan.get("name") or downloads.sanitize_name(name),
                "size": int(request.headers.get("content-length") or 0)}
    if plan.get("canceled"):
        return {"ok": True, "canceled": True, "name": plan.get("name") or downloads.sanitize_name(name)}
    target = plan["path"]
    size = 0
    try:
        with open(target, "wb") as f:
            async for chunk in request.stream():
                if chunk:
                    f.write(chunk)
                    size += len(chunk)
    except OSError as e:
        try:
            os.remove(target)
        except OSError:
            pass
        raise ApiError(f"保存文件失败：{target}（{e.strerror or e}）") from None
    return {"ok": True, "saved": True, "path": target, "name": plan["name"],
            "dir": plan["dir"], "size": size, "auto_dir": bool(plan.get("auto_dir"))}


@router.post("/api/dialog/pick-folder")
async def dialog_pick_folder(request: Request):
    """打开系统文件夹选择对话框（设置页「下载路径 → 选择…」）。"""
    b = await read_body(request)
    current = downloads.normalize_dir(b.get("current") or "") or downloads.configured_dir()
    if not filedlg.is_supported():
        raise ApiError("当前系统不支持文件夹选择对话框，可直接手动填写下载路径")
    try:
        path = await asyncio.to_thread(filedlg.pick_folder_dialog, "选择下载目录", current)
    except Exception as e:  # noqa: BLE001
        raise ApiError(f"无法打开文件夹选择对话框：{e}") from None
    if not path:
        return {"ok": True, "canceled": True, "path": ""}
    return {"ok": True, "path": path}
