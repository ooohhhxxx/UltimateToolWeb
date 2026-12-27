# -*- coding: utf-8 -*-
"""命令通道文件系统（ExecFS，v1.1.25）：SFTP 子系统不可用时的透明兜底。

背景
----
部分嵌入式设备（Dropbear / BusyBox 等精简 sshd）没有可用的 ``sftp-server``，
paramiko ``open_sftp()`` 会报 ``EOF during negotiation``；但 SSH ``exec`` 通道
（运行 ``ls``/``stat``/``cat``/``mv``/``rm``/``mkdir``/``chmod`` 等 shell 命令）
通常可用。同类客户端（如 Electerm 的 SshFs 回退）就是这样在无 SFTP 的设备上
实现文件浏览与下载的。

本类对外提供 ``sftp_ops.SftpOpsMixin`` 所需的 paramiko SFTPClient 子集：
``listdir_attr / stat / mkdir / rmdir / remove / rename / chmod / open``。
挂到 ``SSHSession.sftp`` 后，文件面板、文本编辑、下载/打包、上传全部复用现有逻辑。

实现要点
--------
- 所有路径用 POSIX 单引号转义，避免远端 shell 注入；
- 目录列表优先用 ``stat -c '%A|%s|%Y|%n'``（一次 exec 内 shell 循环），
  不可用时回退 ``ls -la`` 解析（GNU / BusyBox 格式）；
- 读取用 ``cat`` 流式通道，写入用 ``cat >`` 流式通道（关闭写端发送 EOF 后等退出码）；
- 文件名为设备端字节流，按会话编码解码（默认 UTF-8，errors=replace）。
"""
from __future__ import annotations

import posixpath
import re
import stat
import time

STAT_FMT = "%A|%s|%Y|%n"
PROBE_OUT = "utw-exec-ok"

_TYPE_BITS = {
    "d": stat.S_IFDIR, "l": stat.S_IFLNK, "c": stat.S_IFCHR, "b": stat.S_IFBLK,
    "p": stat.S_IFIFO, "s": stat.S_IFSOCK, "-": stat.S_IFREG,
}
_MONTHS = {m: i + 1 for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}
_LS_LINE_RE = re.compile(
    r"^([dlcbps-][rwxstST-]{9})[+.@]?\s+\d+\s+\S+\s+\S+\s+([\d,]+)\s+"
    r"([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d{1,2}:\d{2}|\d{4})\s+(.+)$"
)


def shq(value) -> str:
    """POSIX shell 单引号转义（' → '\\''）。"""
    return "'" + str(value).replace("'", "'\\''") + "'"


class ExecAttr:
    """与 paramiko SFTPAttributes 所需字段兼容的轻量属性对象。"""

    __slots__ = ("filename", "st_mode", "st_size", "st_mtime", "st_atime", "st_uid", "st_gid")

    def __init__(self, filename: str, st_mode: int, st_size: int, st_mtime: int):
        self.filename = filename
        self.st_mode = int(st_mode or 0)
        self.st_size = int(st_size or 0)
        self.st_mtime = int(st_mtime or 0)
        self.st_atime = self.st_mtime
        self.st_uid = 0
        self.st_gid = 0


def mode_from_perm(perm: str) -> int:
    """把 ls / stat 的权限字符串（如 ``drwxr-xr-x``）转成 st_mode。"""
    perm = str(perm or "").strip()
    if len(perm) == 9:  # 没有类型位：按普通文件处理
        perm = "-" + perm
    if len(perm) < 10:
        return stat.S_IFREG | 0o644
    mode = _TYPE_BITS.get(perm[0], stat.S_IFREG)
    p = perm[1:10]
    for i, ch in enumerate(p):
        bit = 1 << (8 - i)
        if ch in "rwx":
            mode |= bit
        elif ch == "s":
            if i == 2:
                mode |= 0o4000 | 0o100
            elif i == 5:
                mode |= 0o2000 | 0o010
        elif ch == "S":
            if i == 2:
                mode |= 0o4000
            elif i == 5:
                mode |= 0o2000
        elif ch == "t":
            if i == 8:
                mode |= 0o1000 | 0o001
        elif ch == "T":
            if i == 8:
                mode |= 0o1000
    return mode


def parse_stat_line(line: str, strip_prefix: bool = False) -> ExecAttr | None:
    """解析 ``stat -c '%A|%s|%Y|%n'`` 的一行输出。"""
    parts = str(line or "").rstrip("\r\n").split("|", 3)
    if len(parts) != 4:
        return None
    perm, size_s, ts_s, name = parts
    perm = perm.strip()
    if len(perm) < 10:
        return None
    if perm[0] not in _TYPE_BITS:
        return None
    if strip_prefix and name.startswith("./"):
        name = name[2:]
    name = name.rstrip("\r\n")
    if not name:
        return None
    try:
        size = int(str(size_s).strip() or 0)
    except ValueError:
        size = 0
    try:
        mtime = int(float(str(ts_s).strip() or 0))
    except ValueError:
        mtime = 0
    return ExecAttr(name, mode_from_perm(perm), size, mtime)


def parse_ls_line(line: str, now: float | None = None) -> ExecAttr | None:
    """解析 ``LC_ALL=C ls -la`` 的一行输出（GNU 与 BusyBox 通用格式）。"""
    m = _LS_LINE_RE.match(str(line or "").rstrip("\r\n"))
    if not m:
        return None
    perm, size_s, mon, day, ytime, tail = m.groups()
    name = tail
    if perm[0] == "l" and " -> " in tail:
        name = tail.split(" -> ", 1)[0]
    try:
        size = int(size_s.replace(",", ""))
    except ValueError:
        size = 0
    try:
        mon_i, day_i = _MONTHS.get(mon, 1), int(day)
        now_f = float(now if now is not None else time.time())
        now_t = time.localtime(now_f)
        if ":" in ytime:
            hh, mm = ytime.split(":", 1)
            year = now_t.tm_year
            t = time.mktime((year, mon_i, day_i, int(hh), int(mm), 0, 0, 0, -1))
            if t > now_f + 86400:  # 超过当前时间的“月 日 时:分”视为去年
                t = time.mktime((year - 1, mon_i, day_i, int(hh), int(mm), 0, 0, 0, -1))
        else:
            t = time.mktime((int(ytime), mon_i, day_i, 0, 0, 0, 0, 0, -1))
    except Exception:
        t = 0
    return ExecAttr(name, mode_from_perm(perm), size, int(t))


class _ExecReadFile:
    """通过 ``cat <file>`` 通道流式读取远端文件。"""

    def __init__(self, fs: "ExecFS", path: str):
        self._fs = fs
        self._closed = False
        self._eof = False
        tr = fs._transport()
        chan = tr.open_session(timeout=fs.timeout)
        try:
            chan.settimeout(fs.timeout)
            chan.exec_command("cat " + shq(path))
            self._chan = chan
            self._f = chan.makefile("rb")
        except Exception as exc:
            try:
                chan.close()
            except Exception:
                pass
            raise OSError(str(exc) or exc.__class__.__name__) from None

    def _stderr_text(self) -> str:
        try:
            buf = b""
            while self._chan.recv_stderr_ready():
                chunk = self._chan.recv_stderr(65536)
                if not chunk:
                    break
                buf += chunk
            return self._fs.decode(buf).strip()
        except Exception:
            return ""

    def _wait_status(self, timeout: float) -> int | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self._chan.exit_status_ready():
                    return int(self._chan.recv_exit_status())
            except Exception:
                return None
            time.sleep(0.02)
        return None

    def read(self, n: int = -1) -> bytes:
        if self._closed:
            return b""
        try:
            data = self._f.read(n)
        except Exception as exc:
            raise OSError(str(exc) or exc.__class__.__name__) from None
        if data == b"" and not self._eof:
            self._eof = True
            rc = self._wait_status(2.0)
            if rc not in (0, None):
                err = self._stderr_text()
                raise OSError(err or f"读取远端文件失败（退出码 {rc}）")
        return data

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for obj in (getattr(self, "_f", None), getattr(self, "_chan", None)):
            try:
                obj.close()
            except Exception:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()
        return False


class _ExecWriteFile:
    """通过 ``cat > <file>`` 通道流式写入远端文件；close 时发 EOF 并检查退出码。"""

    def __init__(self, fs: "ExecFS", path: str):
        self._fs = fs
        self._closed = False
        tr = fs._transport()
        chan = tr.open_session(timeout=fs.timeout)
        try:
            chan.settimeout(fs.timeout)
            chan.exec_command("cat > " + shq(path))
            self._chan = chan
        except Exception as exc:
            try:
                chan.close()
            except Exception:
                pass
            raise OSError(str(exc) or exc.__class__.__name__) from None

    def write(self, data) -> int:
        if self._closed:
            raise OSError("写入失败：已关闭")
        if isinstance(data, str):
            data = data.encode("utf-8", errors="replace")
        try:
            self._chan.sendall(bytes(data))
            return len(data)
        except Exception as exc:
            raise OSError(str(exc) or exc.__class__.__name__) from None

    def _stderr_text(self) -> str:
        try:
            buf = b""
            while self._chan.recv_stderr_ready():
                chunk = self._chan.recv_stderr(65536)
                if not chunk:
                    break
                buf += chunk
            return self._fs.decode(buf).strip()
        except Exception:
            return ""

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        chan = self._chan
        try:
            chan.shutdown_write()  # 发送 EOF，远端 cat 结束
        except Exception:
            pass
        rc = None
        deadline = time.time() + 30.0
        try:
            while time.time() < deadline:
                if chan.exit_status_ready():
                    rc = int(chan.recv_exit_status())
                    break
                if getattr(chan, "closed", False):
                    break
                time.sleep(0.02)
            if rc is None and not chan.exit_status_ready():
                try:
                    chan.close()
                except Exception:
                    pass
                raise OSError("保存文件超时（远端未结束写入）")
            err = self._stderr_text()
            if rc not in (0, None):
                raise OSError(err or f"保存远端文件失败（退出码 {rc}）")
        finally:
            try:
                chan.close()
            except Exception:
                pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            self.close()
        except Exception:
            if exc_type is None:
                raise
        return False


class ExecFS:
    """用 SSH exec 通道模拟 paramiko SFTPClient 的所需子集（见模块说明）。"""

    def __init__(self, client, encoding: str = "utf-8", timeout: float = 15.0):
        self._client = client
        self.encoding = encoding or "utf-8"
        self.timeout = float(timeout or 15.0)
        self._ls_mode = False       # True：stat 不可用，改解析 ls -la
        self._stat_follow = True    # stat -L（跟随符号链接）是否可用
        self._closed = False

    # ---------------- 基础 ----------------
    def decode(self, data: bytes) -> str:
        try:
            return data.decode(self.encoding, errors="replace")
        except Exception:
            return data.decode("utf-8", errors="replace")

    def _transport(self):
        tr = self._client.get_transport() if self._client is not None else None
        if tr is None or not tr.is_active() or not tr.is_authenticated():
            raise OSError("SSH 会话已断开")
        return tr

    def _run(self, cmd: str, timeout: float | None = None) -> tuple[int, bytes, bytes]:
        t = self.timeout if timeout is None else float(timeout)
        try:
            _stdin, out, err = self._client.exec_command(cmd, timeout=t)
            data = out.read()
            er = err.read()
            rc = out.channel.recv_exit_status()
            return int(rc), data, er
        except Exception as exc:
            raise OSError(f"远程命令执行失败：{str(exc) or exc.__class__.__name__}") from None

    def _run_ok(self, cmd: str, err_prefix: str) -> None:
        rc, _out, err = self._run(cmd)
        if rc != 0:
            raise OSError(self.decode(err).strip() or f"{err_prefix}（退出码 {rc}）")

    def probe(self) -> bool:
        """探测 exec 通道可用性，并选择目录列表实现（stat 优先，回退 ls）。"""
        try:
            rc, out, _err = self._run("echo " + PROBE_OUT, timeout=6)
        except Exception:
            return False
        if rc != 0 or self.decode(out).strip() != PROBE_OUT:
            return False
        # 1) stat（要求 %A 带类型字符：用 / 探测必须解析为目录）
        try:
            rc_s, out_s, _e = self._run(f"stat -c '{STAT_FMT}' /", timeout=6)
            if rc_s == 0:
                first = self.decode(out_s).splitlines()[0] if out_s else ""
                attr = parse_stat_line(first)
                if attr is not None and stat.S_ISDIR(attr.st_mode):
                    self._ls_mode = False
                    try:
                        rc_l, out_l, _e2 = self._run(f"stat -L -c '{STAT_FMT}' /", timeout=6)
                        first_l = self.decode(out_l).splitlines()[0] if out_l else ""
                        al = parse_stat_line(first_l) if rc_l == 0 else None
                        self._stat_follow = bool(al is not None and stat.S_ISDIR(al.st_mode))
                    except Exception:
                        self._stat_follow = False
                    return True
        except Exception:
            pass
        # 2) 回退 ls -la
        self._ls_mode = True
        try:
            rc, out, _err = self._run("LC_ALL=C ls -la /", timeout=6)
            if rc != 0:
                return False
            return any(parse_ls_line(line) is not None for line in self.decode(out).splitlines())
        except Exception:
            return False

    def close(self) -> None:
        self._closed = True

    # ---------------- 目录 / 属性 ----------------
    def listdir_attr(self, path: str) -> list[ExecAttr]:
        self._transport()
        p = str(path or "/")
        if not p.startswith("/"):
            p = "/" + p
        if self._ls_mode:
            rc, out, err = self._run(f"LC_ALL=C TZ=UTC ls -la {shq(p)}")
            if rc != 0:
                raise OSError(self.decode(err).strip() or f"无法读取目录：{p}")
            attrs: list[ExecAttr] = []
            for line in self.decode(out).splitlines():
                a = parse_ls_line(line)
                if a is not None and a.filename not in (".", "..") and a.filename:
                    attrs.append(a)
            return attrs
        cmd = (
            f"cd {shq(p)} || exit 3; "
            "for f in * .[!.]* ..?*; do "
            "[ -e \"$f\" ] || [ -L \"$f\" ] || continue; "
            f"stat -c '{STAT_FMT}' \"./$f\" || true; "
            "done"
        )
        rc, out, err = self._run(cmd, timeout=max(self.timeout, 25.0))
        if rc != 0:
            raise OSError(self.decode(err).strip() or f"无法读取目录：{p}")
        attrs = []
        for line in self.decode(out).splitlines():
            a = parse_stat_line(line, strip_prefix=True)
            if a is not None and a.filename not in (".", "..") and a.filename:
                attrs.append(a)
        return attrs

    def stat(self, path: str) -> ExecAttr:
        self._transport()
        p = str(path or "/")
        if not p.startswith("/"):
            p = "/" + p
        base = posixpath.basename(p.rstrip("/")) or "/"
        if not self._ls_mode:
            flag = "-L " if self._stat_follow else ""
            rc, out, err = self._run(f"stat {flag}-c '{STAT_FMT}' {shq(p)}")
            if rc != 0:
                raise OSError(self.decode(err).strip() or f"无法读取文件信息：{p}")
            first = self.decode(out).splitlines()[0] if out else ""
            a = parse_stat_line(first)
            if a is None:
                raise OSError(f"无法解析 stat 输出：{p}")
            a.filename = base
            return a
        rc, out, err = self._run(f"LC_ALL=C TZ=UTC ls -ladL {shq(p)}")
        if rc != 0:
            rc, out, err = self._run(f"LC_ALL=C TZ=UTC ls -lad {shq(p)}")
        if rc != 0:
            raise OSError(self.decode(err).strip() or f"无法读取文件信息：{p}")
        for line in self.decode(out).splitlines():
            a = parse_ls_line(line)
            if a is not None:
                a.filename = base
                return a
        raise OSError(f"无法读取文件信息：{p}")

    # ---------------- 修改类操作 ----------------
    def mkdir(self, path: str, mode=None) -> None:
        self._transport()
        cmd = f"mkdir {shq(path)}"
        if mode:
            cmd = f"mkdir -m {int(mode) & 0o7777:o} {shq(path)}"
        self._run_ok(cmd, "创建目录失败")

    def rmdir(self, path: str) -> None:
        self._transport()
        self._run_ok(f"rmdir {shq(path)}", "删除目录失败")

    def remove(self, path: str) -> None:
        self._transport()
        self._run_ok(f"rm {shq(path)}", "删除文件失败")

    def rename(self, src: str, dst: str) -> None:
        self._transport()
        self._run_ok(f"mv {shq(src)} {shq(dst)}", "重命名失败")

    def chmod(self, path: str, mode) -> None:
        self._transport()
        try:
            m = int(str(mode), 8) if isinstance(mode, str) else int(mode)
        except Exception:
            raise OSError("权限值不正确") from None
        self._run_ok(f"chmod {m & 0o7777:o} {shq(path)}", "修改权限失败")

    # ---------------- 文件读写 ----------------
    def open(self, path: str, mode: str = "rb"):
        self._transport()
        m = str(mode or "rb").replace("b", "")
        if m in ("r", ""):
            return _ExecReadFile(self, str(path))
        if m == "w":
            return _ExecWriteFile(self, str(path))
        raise OSError(f"不支持的打开模式：{mode}")
