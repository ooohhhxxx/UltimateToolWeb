# -*- coding: utf-8 -*-
"""SFTP 文件操作（v1.1.19 从 ssh.py 拆出的混入类，供 SSHManager 继承）。

包含：列目录/建目录/重命名/改权限/递归删除（根目录与 .. 防护）、文本读写（8MB 上限、sha256 乐观锁）、
流式下载、分块上传（取消/进度/记录裁剪）、打包下载（流式 zip、256MB 上限）。
依赖宿主类提供 ``_get()``、``_sftp_of()`` 与 ``_uploads`` 字典。
"""
from __future__ import annotations

import codecs
import hashlib
import os
import stat
import tempfile
import threading
import time
import uuid
import zipfile

from ..contract import ApiError
from . import audit

MAX_ZIP_BYTES = 256 * 1024 * 1024
MAX_TEXT_BYTES = 8 * 1024 * 1024       # 文本编辑器读取上限（超过请直接下载）
MAX_UPLOAD_RECORDS = 50                # 上传进度记录最多保留条数


class SftpOpsMixin:
    # ---------------- SFTP ----------------
    def _sftp_of(self, sid: str):
        sess = self._get(sid)
        if sess is None:
            raise ApiError("会话不存在或已断开", 400)
        if sess.sftp is None:
            raise ApiError("SFTP 不可用（设备可能没装 sftp-server）")
        return sess

    def sftp_list(self, sid: str, path: str = "/") -> dict:
        sess = self._sftp_of(sid)
        path = str(path or "/")
        if not path.startswith("/"):
            path = "/" + path
        try:
            with sess.io_lock:
                attrs = sess.sftp.listdir_attr(path)
            base = path.rstrip("/")
            files = []
            for a in attrs:
                mode = int(getattr(a, "st_mode", 0) or 0)
                name = str(getattr(a, "filename", "") or "")
                mtime = int(getattr(a, "st_mtime", 0) or 0)
                files.append({
                    "name": name,
                    "path": f"{base}/{name}",
                    "size": int(getattr(a, "st_size", 0) or 0),
                    "mtime": mtime,
                    "mtime_str": time.strftime("%m-%d %H:%M", time.localtime(mtime)) if mtime else "",
                    "is_dir": bool(stat.S_ISDIR(mode)),
                    "is_link": bool(stat.S_ISLNK(mode)),
                    "mode": mode,
                })
            files.sort(key=lambda r: (not r["is_dir"], r["name"].lower()))
            sess.last_active = time.time()
            return {"path": path, "files": files}
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(str(exc) or exc.__class__.__name__) from None

    def sftp_mkdir(self, sid: str, path: str) -> dict:
        if audit.readonly():
            audit.block_if_readonly("sftp", "mkdir", "新建远程目录", target=str(path))
        sess = self._sftp_of(sid)
        try:
            with sess.io_lock:
                sess.sftp.mkdir(str(path))
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            audit.log("sftp", "mkdir", target=str(path), ok=False, error=err, host=sess.host_label())
            raise ApiError(err) from None
        audit.log("sftp", "mkdir", target=str(path), ok=True, host=sess.host_label())
        return {"ok": True}

    def sftp_rename(self, sid: str, src: str, dst: str) -> dict:
        if audit.readonly():
            audit.block_if_readonly("sftp", "rename", "重命名", target=str(src))
        sess = self._sftp_of(sid)
        try:
            with sess.io_lock:
                sess.sftp.rename(str(src), str(dst))
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            audit.log("sftp", "rename", target=str(src), old_value=str(src), new_value=str(dst),
                      ok=False, error=err, host=sess.host_label())
            raise ApiError(err) from None
        audit.log("sftp", "rename", target=str(src), old_value=str(src), new_value=str(dst),
                  ok=True, host=sess.host_label())
        return {"ok": True}

    def sftp_chmod(self, sid: str, path: str, mode) -> dict:
        if audit.readonly():
            audit.block_if_readonly("sftp", "chmod", "修改权限", target=str(path))
        sess = self._sftp_of(sid)
        try:
            if isinstance(mode, str):
                s = mode.strip().lower().replace("0o", "")
                if not s or any(c not in "01234567" for c in s):
                    raise ValueError("权限值不正确（示例：755）")
                m = int(s, 8)
            else:
                m = int(mode)
                if m < 0:
                    raise ValueError("权限值不正确（示例：755）")
        except ValueError as exc:
            raise ApiError(str(exc)) from None
        mode_text = oct(m)[2:]
        try:
            with sess.io_lock:
                sess.sftp.chmod(str(path), m)
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            audit.log("sftp", "chmod", target=str(path), new_value=mode_text, ok=False,
                      error=err, host=sess.host_label())
            raise ApiError(err) from None
        audit.log("sftp", "chmod", target=str(path), new_value=mode_text, ok=True, host=sess.host_label())
        return {"ok": True}

    def _rmtree(self, sftp, path: str) -> None:
        for a in sftp.listdir_attr(path):
            child = path.rstrip("/") + "/" + a.filename
            if stat.S_ISDIR(a.st_mode or 0):
                self._rmtree(sftp, child)
            else:
                sftp.remove(child)
        sftp.rmdir(path)

    def sftp_delete(self, sid: str, path: str, is_dir: bool = False) -> dict:
        if audit.readonly():
            audit.block_if_readonly("sftp", "delete", "删除文件", target=str(path))
        sess = self._sftp_of(sid)
        path = str(path or "").strip()
        parts = [p for p in path.split("/") if p]
        if not parts or any(p == ".." for p in parts):
            raise ApiError("不能删除根目录或包含 .. 的路径")
        try:
            with sess.io_lock:
                if is_dir:
                    self._rmtree(sess.sftp, path)
                else:
                    sess.sftp.remove(path)
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            audit.log("sftp", "delete", target=path, ok=False, error=err, host=sess.host_label())
            raise ApiError(err) from None
        audit.log("sftp", "delete", target=path, ok=True, host=sess.host_label())
        return {"ok": True}

    def sftp_read_text(self, sid: str, path: str, encoding: str | None = None) -> dict:
        sess = self._sftp_of(sid)
        enc = str(encoding or "utf-8")
        try:
            codecs.lookup(enc)
        except LookupError:
            enc = "utf-8"
        try:
            with sess.io_lock:
                st = sess.sftp.stat(str(path))
                size_hint = int(getattr(st, "st_size", 0) or 0)
                if size_hint > MAX_TEXT_BYTES:
                    raise ApiError(
                        f"文件过大（{size_hint / 1048576:.1f} MB），请直接下载查看"
                        f"（文本编辑最大支持 {MAX_TEXT_BYTES // 1048576} MB）"
                    )
                with sess.sftp.open(str(path), "rb") as f:
                    raw = f.read(MAX_TEXT_BYTES + 1)
            mtime = int(getattr(st, "st_mtime", 0) or 0)
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(str(exc) or exc.__class__.__name__) from None
        if len(raw) > MAX_TEXT_BYTES:
            raise ApiError(
                f"文件过大，请直接下载查看（文本编辑最大支持 {MAX_TEXT_BYTES // 1048576} MB）"
            )
        binary = b"\x00" in raw[:8192]
        lossy = False
        if binary:
            text = raw.hex()
        else:
            try:
                text = raw.decode(enc)
            except UnicodeDecodeError:
                lossy = True
                text = raw.decode(enc, errors="replace")
            except LookupError:
                enc = "utf-8"
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    lossy = True
                    text = raw.decode("utf-8", errors="replace")
        return {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "size": len(raw),
            "mtime": mtime,
            "binary": binary,
            "lossy": lossy,
            "readonly": False,
            "text": text,
            "encoding": enc,
        }

    def sftp_write_text(self, sid: str, path: str, text: str, encoding: str | None = None,
                        expected_sha256: str | None = None) -> dict:
        if audit.readonly():
            audit.block_if_readonly("sftp", "save", "保存文件", target=str(path))
        sess = self._sftp_of(sid)
        enc = str(encoding or "utf-8")
        try:
            codecs.lookup(enc)
        except LookupError:
            enc = "utf-8"
        text = str(text)
        data = text.encode(enc, errors="replace")
        meta = f"{len(text)} 字符 / {enc}"
        try:
            with sess.io_lock:
                if expected_sha256:
                    try:
                        with sess.sftp.open(str(path), "rb") as f:
                            cur = hashlib.sha256(f.read()).hexdigest()
                    except Exception:
                        cur = None
                    if cur is not None and cur != str(expected_sha256):
                        raise ApiError("文件已被修改，请重新加载后再保存")
                with sess.sftp.open(str(path), "wb") as f:
                    f.write(data)
        except ApiError:
            raise
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            audit.log("sftp", "save", target=str(path), new_value=meta, ok=False, error=err,
                      host=sess.host_label())
            raise ApiError(err) from None
        audit.log("sftp", "save", target=str(path), new_value=meta, ok=True, host=sess.host_label())
        return {"ok": True, "path": str(path), "size": len(data)}

    def sftp_download_iter(self, sid: str, path: str):
        sess = self._sftp_of(sid)
        try:
            with sess.io_lock:
                st = sess.sftp.stat(str(path))
                fh = sess.sftp.open(str(path), "rb")
            size = int(getattr(st, "st_size", 0) or 0)
        except Exception as exc:
            raise ApiError(str(exc) or exc.__class__.__name__) from None

        def gen():
            try:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    yield chunk
            finally:
                try:
                    fh.close()
                except Exception:
                    pass
        name = os.path.basename(str(path).rstrip("/")) or "download"
        return sess, size, gen(), name

    @staticmethod
    def _safe_upload_name(name) -> str:
        base = str(name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
        return "upload.bin" if base in ("", ".", "..") else base

    def _prune_uploads(self, keep: int = MAX_UPLOAD_RECORDS) -> None:
        """只保留最近 keep 条已结束的上传记录，避免长期运行字典无限增长。"""
        finished = [uid for uid, rec in self._uploads.items()
                    if rec.get("state") in ("done", "error", "cancelled")]
        for uid in finished[: max(0, len(finished) - keep)]:
            self._uploads.pop(uid, None)

    def sftp_upload(self, sid: str, remote: str, files: list, upload_id: str | None = None) -> dict:
        """上传文件。files 每项为 (name, bytes) 或 (name, fileobj)；fileobj 会分块读取，避免整文件进内存。"""
        uid = upload_id or uuid.uuid4().hex[:16]
        if audit.readonly():
            audit.block_if_readonly("sftp", "upload", "上传文件", target="上传请求")
        sess = self._sftp_of(sid)
        remote = str(remote or ".")
        total = 0
        for _name, src in files:
            if isinstance(src, (bytes, bytearray, memoryview)):
                total += len(src)
                continue
            try:
                pos = src.tell()
                src.seek(0, os.SEEK_END)
                total += max(0, src.tell() - pos)
                src.seek(pos)
            except Exception:
                pass
        with self._lock:
            self._prune_uploads()
            self._uploads[uid] = {"ok": True, "progress": 0, "state": "uploading", "done": 0,
                                  "total": total, "message": ""}
            cancel = threading.Event()
            self._uploads[uid]["_cancel"] = cancel

        def _progress(done: int) -> None:
            self._uploads[uid]["done"] = done
            self._uploads[uid]["progress"] = int(done * 100 / total) if total else 100

        shown: list[str] = []
        try:
            done = 0
            with sess.io_lock:
                for raw_name, src in files:
                    name = self._safe_upload_name(raw_name)
                    target = f"{remote.rstrip('/')}/{name}" if remote not in ("", ".") else name
                    shown.append(f"{remote}/{name}" if remote else name)
                    with sess.sftp.open(target, "wb") as rfh:
                        if isinstance(src, (bytes, bytearray, memoryview)):
                            data = bytes(src)
                            pos = 0
                            while pos < len(data):
                                if cancel.is_set():
                                    self._uploads[uid].update(state="cancelled", message="上传已取消")
                                    raise ApiError("上传已取消")
                                chunk = data[pos:pos + 65536]
                                rfh.write(chunk)
                                pos += len(chunk)
                                done += len(chunk)
                                _progress(done)
                        else:
                            try:
                                src.seek(0)
                            except Exception:
                                pass
                            while True:
                                if cancel.is_set():
                                    self._uploads[uid].update(state="cancelled", message="上传已取消")
                                    raise ApiError("上传已取消")
                                chunk = src.read(65536)
                                if not chunk:
                                    break
                                if isinstance(chunk, str):
                                    chunk = chunk.encode("utf-8")
                                rfh.write(chunk)
                                done += len(chunk)
                                _progress(done)
            self._uploads[uid].update(state="done", progress=100, message="")
            with self._lock:
                self._prune_uploads()
            audit.log("sftp", "upload", target="上传请求", new_value="见传输进度", ok=True,
                      host=sess.host_label())
            return {"ok": True, "files": shown, "upload_id": uid}
        except ApiError:
            raise
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            self._uploads[uid].update(state="error", message=err)
            audit.log("sftp", "upload", target="上传请求", new_value="见传输进度", ok=False,
                      error=err, host=sess.host_label())
            raise ApiError(err) from None

    def upload_cancel(self, upload_id: str) -> dict:
        rec = self._uploads.get(str(upload_id or ""))
        if rec and "_cancel" in rec:
            rec["_cancel"].set()
            return {"ok": True, "cancelled": True}
        return {"ok": True, "cancelled": False}

    def upload_progress(self, upload_id: str) -> dict:
        rec = self._uploads.get(str(upload_id or ""))
        if not rec:
            return {"ok": False, "progress": 0, "state": "unknown"}
        return {k: v for k, v in rec.items() if not k.startswith("_") and k != "ok"} | {"ok": True}

    def sftp_zip(self, sid: str, paths: list[str], archive_name: str = "download"):
        """把远端文件/目录打包为 zip。返回 (临时文件对象, 文件数)：内容较多时自动落盘，避免整包驻留内存。

        打包下载属于纯读取操作，只读模式下允许执行（v1.1.18 起不再误拦）。
        """
        sess = self._sftp_of(sid)
        if not isinstance(paths, list) or not paths:
            raise ApiError("请选择要打包的文件")
        tmp = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
        total = 0
        count = 0
        try:
            with sess.io_lock:
                with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                    for p in paths:
                        total, count = self._zip_add(sess.sftp, zf, str(p), total, count)
                        if total > MAX_ZIP_BYTES:
                            raise ApiError("打包内容超过 256 MB 上限，请分批下载")
            tmp.seek(0)
        except ApiError:
            tmp.close()
            raise
        except Exception as exc:
            tmp.close()
            raise ApiError(str(exc) or exc.__class__.__name__) from None
        audit.log("sftp", "download", target="打包下载", new_value=f"{count} 个文件",
                  ok=True, host=sess.host_label())
        return tmp, count

    def _zip_add(self, sftp, zf: zipfile.ZipFile, path: str, total: int, count: int) -> tuple[int, int]:
        st = sftp.stat(path)
        if stat.S_ISDIR(st.st_mode or 0):
            for a in sftp.listdir_attr(path):
                total, count = self._zip_add(sftp, zf, path.rstrip("/") + "/" + a.filename, total, count)
            return total, count
        arc = path.replace("\\", "/").lstrip("/")
        try:
            dt = time.localtime(int(getattr(st, "st_mtime", 0) or time.time()))[:6]
        except Exception:
            dt = time.localtime()[:6]
        if dt[0] < 1980:
            dt = (1980, 1, 1, 0, 0, 0)
        info = zipfile.ZipInfo(arc, date_time=dt)
        info.compress_type = zipfile.ZIP_DEFLATED
        with sftp.open(path, "rb") as f, zf.open(info, "w") as dest:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_ZIP_BYTES:
                    raise ApiError("打包内容超过 256 MB 上限，请分批下载")
                dest.write(chunk)
        return total, count + 1
