# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import copy
import csv
import io
import json
import os
import time
import uuid
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from starlette.concurrency import iterate_in_threadpool

from app import store
from app.routers.common import read_body
from app.services.ssh import manager as ssh

router = APIRouter()

# ---------------- SFTP ----------------
@router.post("/api/sftp/list")
async def sftp_list(request: Request):
    b = await read_body(request)
    return await asyncio.to_thread(ssh.sftp_list, b.get("session_id", ""), b.get("path", "/"))


@router.post("/api/sftp/mkdir")
async def sftp_mkdir(request: Request):
    b = await read_body(request)
    return await asyncio.to_thread(ssh.sftp_mkdir, b.get("session_id", ""), b.get("path", ""))


@router.post("/api/sftp/rename")
async def sftp_rename(request: Request):
    b = await read_body(request)
    return await asyncio.to_thread(ssh.sftp_rename, b.get("session_id", ""), b.get("src", ""), b.get("dst", ""))


@router.post("/api/sftp/chmod")
async def sftp_chmod(request: Request):
    b = await read_body(request)
    return await asyncio.to_thread(ssh.sftp_chmod, b.get("session_id", ""), b.get("path", ""), b.get("mode", "644"))


@router.post("/api/sftp/delete")
async def sftp_delete(request: Request):
    b = await read_body(request)
    return await asyncio.to_thread(ssh.sftp_delete, b.get("session_id", ""), b.get("path", ""), bool(b.get("is_dir")))


@router.get("/api/sftp/read-text")
def sftp_read_text(session_id: str = "", path: str = "", encoding: str | None = None):
    return ssh.sftp_read_text(session_id, path, encoding)


@router.post("/api/sftp/write-text")
async def sftp_write_text(request: Request):
    b = await read_body(request)
    return await asyncio.to_thread(ssh.sftp_write_text, b.get("session_id", ""), b.get("path", ""),
                                   b.get("text", ""), b.get("encoding"), b.get("expected_sha256"))


@router.get("/api/sftp/download")
def sftp_download(session_id: str = "", path: str = ""):
    sess, size, gen, name = ssh.sftp_download_iter(session_id, path)
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
        "Cache-Control": "no-store",
        "X-Remote-Size": str(size),
        "Access-Control-Expose-Headers": "X-Remote-Size, Content-Disposition",
    }
    # SFTP 读取是阻塞 I/O，逐块放进线程池迭代，避免大文件下载时卡住事件循环
    return StreamingResponse(iterate_in_threadpool(gen), media_type="application/octet-stream", headers=headers)


@router.post("/api/sftp/download-save")
async def sftp_download_save(request: Request):
    """SFTP 单文件下载并保存到本机（v1.1.24）：按 downloadDir / 系统另存为对话框决定位置，服务端流式落盘。"""
    b = await read_body(request)
    from app.services import downloads
    return await asyncio.to_thread(
        downloads.save_sftp_download, ssh, str(b.get("session_id") or ""), str(b.get("path") or "")
    )


@router.post("/api/sftp/upload")
async def sftp_upload(session_id: str = Form(""), remote: str = Form("."),
                      upload_id: str | None = Form(None), files: list[UploadFile] = File(default=[])):
    # 传文件对象而不是整文件 bytes：Starlette 的 UploadFile 超过 1MB 会自动落盘（SpooledTemporaryFile），
    # 由工作线程分块读取上传，避免大文件在内存中重复占用。
    packed: list[tuple[str, object]] = []
    for f in files:
        try:
            f.file.seek(0)
        except Exception:
            pass
        packed.append((f.filename or "upload.bin", f.file))
    return await asyncio.to_thread(ssh.sftp_upload, session_id, remote, packed, upload_id)


@router.post("/api/sftp/upload-cancel")
async def sftp_upload_cancel(request: Request):
    return ssh.upload_cancel((await read_body(request)).get("upload_id", ""))


@router.get("/api/sftp/upload-progress")
def sftp_upload_progress(upload_id: str = ""):
    return ssh.upload_progress(upload_id)


@router.post("/api/sftp/zip")
async def sftp_zip(request: Request):
    b = await read_body(request)
    zip_file, count = await asyncio.to_thread(ssh.sftp_zip, b.get("session_id", ""),
                                              b.get("paths", []), b.get("archive_name", "download"))
    name = str(b.get("archive_name") or "download")
    if not name.lower().endswith(".zip"):
        name += ".zip"
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
        "Cache-Control": "no-store",
        "X-Zip-Files": str(count),
    }

    def _iter_zip():
        try:
            while True:
                chunk = zip_file.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                zip_file.close()
            except Exception:
                pass

    return StreamingResponse(_iter_zip(), media_type="application/zip", headers=headers)


