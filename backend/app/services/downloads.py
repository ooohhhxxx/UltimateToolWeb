# -*- coding: utf-8 -*-
"""下载保存目标决策与落盘（v1.1.24）。

统一处理「下载文件保存到哪里」：
- 设置项 ``downloadDir`` 非空：直接保存到该目录，同名文件自动追加 `` (2)`` 等序号，不弹对话框；
- 为空（默认）：每次弹出系统「另存为」对话框让用户自选位置，并记住上次选择的目录作为下次起点；
- 系统对话框不可用（非 Windows / 调用异常）：返回 ``fallback=True``，由前端回退到浏览器下载。

供路由层在工作线程（asyncio.to_thread）调用；``filedlg`` 的具体对话框函数可在测试中 monkeypatch。
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from .. import store
from ..contract import ApiError
from . import audit, filedlg

log = logging.getLogger("utw.downloads")

SETTING_KEY = "downloadDir"
LAST_DIR_PREF = "download.last_dir"
MAX_NAME_LEN = 180
INVALID_CHARS = '<>:"|?*'


def normalize_dir(raw) -> str:
    """规范化设置/请求中的目录字符串：去空白、展开环境变量与 ~、去掉多余结尾分隔符；空或含 NUL 返回 ""。"""
    s = str(raw or "").strip()
    if not s or "\x00" in s:
        return ""
    try:
        s = os.path.expandvars(os.path.expanduser(s))
    except Exception:
        pass
    while len(s) > 1 and s[-1] in ("\\", "/") and not (len(s) == 3 and s[1] == ":"):
        s = s[:-1]
    return s[:500]


def configured_dir() -> str:
    """当前设置的下载路径（空 = 每次弹出另存为）。"""
    try:
        raw = store.settings().get(SETTING_KEY) or ""
    except Exception:
        raw = ""
    return normalize_dir(raw)


def sanitize_name(name) -> str:
    """把远端文件名转成 Windows 可用的本地文件名（非法字符替换为下划线、处理设备名与结尾点）。"""
    base = str(name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    base = "".join("_" if (ch in INVALID_CHARS or ord(ch) < 32) else ch for ch in base)
    base = base.rstrip(". ")
    stem = base.split(".", 1)[0].upper()
    if stem in {"CON", "PRN", "AUX", "NUL"} or (
        len(stem) == 4 and stem[:3] in {"COM", "LPT"} and stem[3].isdigit()
    ):
        base = "_" + base
    if not base or base in (".", ".."):
        base = "download.bin"
    if len(base) > MAX_NAME_LEN:
        root, ext = os.path.splitext(base)
        ext = ext[:32]
        base = root[: max(1, MAX_NAME_LEN - len(ext))] + ext
    return base


def unique_path(directory: str, name: str) -> Path:
    """目录内不覆盖已有文件：重名时依次尝试 ``name (2).ext``、``name (3).ext``…"""
    base = Path(directory) / name
    if not base.exists():
        return base
    root, ext = os.path.splitext(name)
    i = 2
    while True:
        cand = Path(directory) / f"{root} ({i}){ext}"
        if not cand.exists():
            return cand
        i += 1


def _initial_dir() -> str:
    d = configured_dir()
    if d:
        return d
    last = ""
    try:
        last = normalize_dir(store.preference(LAST_DIR_PREF, "") or "")
    except Exception:
        last = ""
    if last and os.path.isdir(last):
        return last
    dl = Path.home() / "Downloads"
    try:
        if dl.is_dir():
            return str(dl)
    except Exception:
        pass
    return str(Path.home())


def _remember_dir(path: str) -> None:
    try:
        d = normalize_dir(os.path.dirname(os.path.abspath(path)))
        if d and os.path.isdir(d):
            store.set_preference(LAST_DIR_PREF, d)
    except Exception:
        pass


def prepare_target(name: str, title: str = "保存文件") -> dict:
    """决定本次下载保存路径。

    Returns:
        成功：``{"path": 完整路径, "name": 本地文件名, "dir": 目录, "auto_dir": 是否来自设置目录}``
        用户取消：``{"canceled": True, "name": 安全文件名}``
        不可用时：``{"fallback": True, "name": 安全文件名}``
    """
    safe = sanitize_name(name)
    d = configured_dir()
    if d:
        try:
            os.makedirs(d, exist_ok=True)
        except OSError as e:
            raise ApiError(f"下载路径不可用：{d}（{e.strerror or e}）") from None
        if not os.path.isdir(d):
            raise ApiError(f"下载路径不是文件夹：{d}")
        target = unique_path(d, safe)
        return {"path": str(target), "name": target.name, "dir": d, "auto_dir": True}
    if not filedlg.is_supported():
        return {"fallback": True, "name": safe}
    try:
        chosen = filedlg.save_file_dialog(title, safe, _initial_dir())
    except Exception as e:  # noqa: BLE001
        log.warning("打开保存对话框失败，回退浏览器下载：%s", e)
        return {"fallback": True, "name": safe}
    if not chosen:
        return {"canceled": True, "name": safe}
    full = os.path.abspath(chosen)
    try:
        parent = os.path.dirname(full)
        if parent:
            os.makedirs(parent, exist_ok=True)
    except OSError as e:
        raise ApiError(f"保存目录不可用：{os.path.dirname(full) or full}（{e.strerror or e}）") from None
    _remember_dir(full)
    return {"path": full, "name": os.path.basename(full), "dir": os.path.dirname(full), "auto_dir": False}


def _write_atomic(path: str, data: bytes) -> None:
    """整块写入（数据下载可能有 16MB 级）；失败时清理残留文件。"""
    try:
        with open(path, "wb") as f:
            f.write(data)
    except OSError as e:
        try:
            os.remove(path)
        except OSError:
            pass
        raise ApiError(f"保存文件失败：{path}（{e.strerror or e}）") from None


def save_ssh_download(manager, sid: str, path: str, timeout: float = 60.0) -> dict:
    """终端 ``sz`` 下载并按 downloadDir / 另存为对话框落盘。

    v1.1.26：会话已有文件通道（原生 SFTP，或 v1.1.25 的命令通道 ExecFS）时优先走它——SFTP 为二进制安全传输，
    不依赖远端 ``wc`` / ``cat``；失败（非用户取消）再回落到 exec 通道的 ``cat`` 流式读取。
    """
    sess = None
    try:
        sess = manager._get(sid or manager._active_id)
    except Exception:  # noqa: BLE001
        sess = None
    if sess is not None and getattr(sess, "sftp", None) is not None and hasattr(manager, "sftp_download_iter"):
        try:
            return save_sftp_download(manager, sid, path)
        except ApiError as e:
            if "已停止" in str(getattr(e, "message", "")):
                raise
            log.warning("文件通道下载失败，改用 exec 通道：%s", getattr(e, "message", e))
    fname, data = manager.exec_download(sid, path, timeout)
    plan = prepare_target(fname, "保存远程文件")
    if plan.get("fallback"):
        return {"ok": True, "fallback": True, "name": plan.get("name") or sanitize_name(fname),
                "size": len(data)}
    if plan.get("canceled"):
        return {"ok": True, "canceled": True, "name": plan.get("name") or sanitize_name(fname),
                "size": len(data)}
    _write_atomic(plan["path"], data)
    log.info("命令通道下载已保存：%s → %s（%d 字节）", path, plan["path"], len(data))
    return {"ok": True, "saved": True, "path": plan["path"], "name": plan["name"],
            "dir": plan["dir"], "size": len(data), "auto_dir": bool(plan.get("auto_dir"))}


def save_sftp_download(manager, sid: str, path: str) -> dict:
    """SFTP 单文件下载：流式写入保存目标（不把整文件堆在浏览器内存里）。"""
    sess, size, gen, name = manager.sftp_download_iter(sid, path)
    plan = prepare_target(name, "保存远程文件")
    if plan.get("fallback"):
        try:
            gen.close()
        except Exception:
            pass
        return {"ok": True, "fallback": True, "name": plan.get("name") or sanitize_name(name),
                "size": int(size or 0)}
    if plan.get("canceled"):
        try:
            gen.close()
        except Exception:
            pass
        return {"ok": True, "canceled": True, "name": plan.get("name") or sanitize_name(name),
                "size": int(size or 0)}
    target = plan["path"]
    written = 0
    try:
        with open(target, "wb") as f:
            for chunk in gen:
                if not chunk:
                    continue
                f.write(chunk)
                written += len(chunk)
    except OSError as e:
        try:
            os.remove(target)
        except OSError:
            pass
        raise ApiError(f"保存文件失败：{target}（{e.strerror or e}）") from None
    finally:
        try:
            gen.close()
        except Exception:
            pass
    if int(size or 0) > 0 and written != int(size):
        try:
            os.remove(target)
        except OSError:
            pass
        raise ApiError(f"下载不完整：实收 {written} / 应为 {int(size)} 字节")
    try:
        audit.log("sftp", "download", target=str(path),
                  new_value=f"{written} bytes → {target}", ok=True, host=sess.host_label())
    except Exception:
        pass
    log.info("SFTP 下载已保存：%s → %s（%d 字节）", path, target, written)
    return {"ok": True, "saved": True, "path": target, "name": plan["name"],
            "dir": plan["dir"], "size": written, "auto_dir": bool(plan.get("auto_dir"))}
