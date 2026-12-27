# -*- coding: utf-8 -*-
"""v1.1.25 能力测试：无 SFTP 子系统时的命令通道文件系统（ExecFS）兜底。

FakeClient / FakeFS 实现了 ExecFS 生成的 shell 命令（echo/stat/ls -la/cat/cat >/mkdir/rmdir/rm/mv/chmod），
用于覆盖：SFTP 失败自动切换 exec 模式、重试一次、ls 回退解析、全部 SFTP 操作的 API 行为、
以及 exec 也不可用时保持原报错提示。
"""
from __future__ import annotations

import io
import os
import posixpath
import shlex
import stat
import time
import zipfile

import paramiko
import pytest

from app.services import exec_fs
from app.services.exec_fs import ExecFS, mode_from_perm, parse_ls_line, parse_stat_line, shq
from app.services.ssh import SSHSession, manager as ssh


# ---------------- 解析单元测试 ----------------

def test_parsers_stat_and_ls_lines():
    a = parse_stat_line("-rw-r--r--|123|1700000000|./hello world.txt", strip_prefix=True)
    assert a.filename == "hello world.txt" and a.st_size == 123 and a.st_mtime == 1700000000
    assert stat.S_ISREG(a.st_mode) and (a.st_mode & 0o777) == 0o644
    d = parse_stat_line("drwxr-xr-x|4096|1700000001|/docs")
    assert stat.S_ISDIR(d.st_mode) and (d.st_mode & 0o777) == 0o755
    ln = parse_stat_line("lrwxrwxrwx|7|1700000002|./link")
    assert stat.S_ISLNK(ln.st_mode)
    assert parse_stat_line("garbage") is None
    assert parse_stat_line("-rw-r--r--|1|2") is None

    now = 1735000000.0  # 2024-12-24 前后
    gnu = parse_ls_line("-rw-r--r--    1 root     root          414 Dec 27 13:55 .ash_history", now=now)
    assert gnu.filename == ".ash_history" and gnu.st_size == 414
    assert time.localtime(gnu.st_mtime).tm_mon == 12 and time.localtime(gnu.st_mtime).tm_mday == 27
    year_line = parse_ls_line("drwxr-xr-x 2 root root 4096 Dec 27  2025 docs", now=now)
    assert year_line.filename == "docs" and stat.S_ISDIR(year_line.st_mode)
    assert time.localtime(year_line.st_mtime).tm_year == 2025
    link_line = parse_ls_line("lrwxrwxrwx 1 root root 9 Dec 27 13:55 ln -> /etc/hosts", now=now)
    assert link_line.filename == "ln" and stat.S_ISLNK(link_line.st_mode)
    weird = parse_ls_line("-rw-r--r-- 1 1000 1000 12 Dec 27 13:55 name with spaces.txt", now=now)
    assert weird.filename == "name with spaces.txt"
    assert parse_ls_line("total 8", now=now) is None

    assert mode_from_perm("rw-r--r--") == (stat.S_IFREG | 0o644)
    assert mode_from_perm("rwsr-Sr-t") & 0o7000 == 0o7000
    assert shq("/tmp/it's a file.txt") == "'/tmp/it'\\''s a file.txt'"


# ---------------- Fake SSH 客户端（解释 ExecFS 命令） ----------------

class FakeFS:
    def __init__(self, stat_ok: bool = True):
        self.stat_ok = stat_ok
        self.dirs = {"/", "/docs"}
        self.files = {
            "/hello.txt": b"hello from utw mock ssh server\n",
            "/docs/readme.md": b"# doc\nsecond line\n",
        }
        self.modes = {"/": 0o755, "/docs": 0o755, "/hello.txt": 0o644, "/docs/readme.md": 0o644}
        self.mtimes = {"/": 1700000100, "/docs": 1700000200, "/hello.txt": 1700000300, "/docs/readme.md": 1700000400}

    @staticmethod
    def norm(p: str) -> str:
        p = str(p or "/")
        return posixpath.normpath("/" + p.lstrip("/"))

    def parent(self, p: str) -> str:
        return posixpath.dirname(p.rstrip("/")) or "/"

    def is_dir(self, p: str) -> bool:
        return self.norm(p) in self.dirs

    def perm_str(self, p: str) -> str:
        p = self.norm(p)
        kind = stat.S_IFDIR if p in self.dirs else stat.S_IFREG
        return stat.filemode(kind | self.modes.get(p, 0o644))

    def size(self, p: str) -> int:
        p = self.norm(p)
        if p in self.files:
            return len(self.files[p])
        return 4096 if p in self.dirs else 0

    def mtime(self, p: str) -> int:
        return int(self.mtimes.get(self.norm(p), 1700000000))

    def entries(self, d: str):
        d = self.norm(d)
        if d not in self.dirs:
            raise FileNotFoundError(d)
        names = []
        for p in list(self.files) + list(self.dirs):
            if p != "/" and self.parent(p) == d:
                names.append(posixpath.basename(p))
        return sorted(set(names))

    def ls_line(self, p: str, display: str | None = None) -> str:
        p = self.norm(p)
        return (f"{self.perm_str(p)} 1 root root {self.size(p)} "
                f"Dec 27  2025 {display if display is not None else p}")

    def run(self, cmd: str):
        c = cmd.strip()
        if c == "echo utw-exec-ok":
            return 0, b"utw-exec-ok\n", b""
        if c.startswith("cd ") and "for f in * .[!.]* ..?*" in c:
            q = c[len("cd "):].split(" || exit 3;", 1)[0].strip()
            d = self._unquote_token(q)
            try:
                lines = []
                for name in self.entries(d):
                    p = self._join(d, name)
                    lines.append(f"{self.perm_str(p)}|{self.size(p)}|{self.mtime(p)}|./{name}\n")
                return 0, "".join(lines).encode("utf-8"), b""
            except FileNotFoundError:
                return 3, b"", f"cd: can't cd to {d}\n".encode()
        if c.startswith("stat "):
            if not self.stat_ok:
                return 1, b"", b"stat: applet not found\n"
            args = shlex.split(c)
            follow = "-L" in args
            rest = [a for a in args[1:] if not a.startswith("-")]
            if len(rest) < 2:
                return 1, b"", b"stat: usage\n"
            p = self.norm(rest[-1])
            if p not in self.dirs and p not in self.files:
                return 1, b"", f"stat: cannot stat '{rest[-1]}': No such file or directory\n".encode()
            line = f"{self.perm_str(p)}|{self.size(p)}|{self.mtime(p)}|{rest[-1]}\n"
            return 0, line.encode("utf-8"), b""
        if c.startswith("LC_ALL=C TZ=UTC ls -la ") or c.startswith("LC_ALL=C ls -la "):
            args = shlex.split(c)
            p = self.norm(args[-1])
            if p not in self.dirs:
                return 1, b"", f"ls: {p}: No such file or directory\n".encode()
            lines = ["total 8\n", self.ls_line(p, ".") + "\n", self.ls_line(self.parent(p) if p != "/" else "/", "..") + "\n"]
            for name in self.entries(p):
                lines.append(self.ls_line(self._join(p, name), name) + "\n")
            return 0, "".join(lines).encode("utf-8"), b""
        if c.startswith("LC_ALL=C TZ=UTC ls -ladL ") or c.startswith("LC_ALL=C TZ=UTC ls -lad "):
            args = shlex.split(c)
            p = self.norm(args[-1])
            if p not in self.dirs and p not in self.files:
                return 1, b"", f"ls: {p}: No such file or directory\n".encode()
            return 0, (self.ls_line(p, args[-1]) + "\n").encode("utf-8"), b""
        if c.startswith("mkdir "):
            words = shlex.split(c)
            if len(words) >= 4 and words[1] == "-m":
                p = self.norm(words[-1]); mode = int(words[2], 8)
            else:
                p = self.norm(words[-1]); mode = 0o755
            if p in self.dirs or p in self.files:
                return 1, b"", b"mkdir: File exists\n"
            if self.parent(p) not in self.dirs:
                return 1, b"", b"mkdir: No such file or directory\n"
            self.dirs.add(p); self.modes[p] = mode; self.mtimes[p] = int(time.time())
            return 0, b"", b""
        if c.startswith("rmdir "):
            p = self.norm(shlex.split(c)[-1])
            if p not in self.dirs:
                return 1, b"", b"rmdir: No such directory\n"
            if self.entries(p):
                return 1, b"", b"rmdir: Directory not empty\n"
            self.dirs.remove(p); return 0, b"", b""
        if c.startswith("rm "):
            p = self.norm(shlex.split(c)[-1])
            if p in self.files:
                self.files.pop(p); return 0, b"", b""
            if p in self.dirs:
                return 1, b"", b"rm: Is a directory\n"
            return 1, b"", b"rm: No such file\n"
        if c.startswith("mv "):
            words = shlex.split(c); src, dst = self.norm(words[-2]), self.norm(words[-1])
            if src not in self.files and src not in self.dirs:
                return 1, b"", b"mv: No such file\n"
            if dst in self.dirs:
                dst = self._join(dst, posixpath.basename(src))
            def _move(key):
                if key == src:
                    return dst
                if key.startswith(src + "/"):
                    return dst + key[len(src):]
                return key
            self.files = {_move(k): v for k, v in self.files.items()}
            self.dirs = {_move(k) for k in self.dirs}
            self.modes = {_move(k): v for k, v in self.modes.items()}
            self.mtimes = {_move(k): v for k, v in self.mtimes.items()}
            return 0, b"", b""
        if c.startswith("chmod "):
            words = shlex.split(c); m = int(words[-2], 8); p = self.norm(words[-1])
            if p not in self.files and p not in self.dirs:
                return 1, b"", b"chmod: No such file\n"
            self.modes[p] = m; return 0, b"", b""
        return 127, b"", f"unsupported command: {c}\n".encode()

    @staticmethod
    def _join(d: str, name: str) -> str:
        return (d.rstrip("/") + "/" + name) if d != "/" else "/" + name

    @staticmethod
    def _unquote_token(tok: str) -> str:
        if tok.startswith("'") and tok.endswith("'"):
            return tok[1:-1].replace("'\\''", "'")
        return tok

    def cat_read(self, path: str):
        p = self.norm(path)
        if p in self.dirs:
            return b"", 1, b"cat: Is a directory\n"
        if p not in self.files:
            return b"", 1, f"cat: {path}: No such file or directory\n".encode()
        return self.files[p], 0, b""

    def cat_write(self, path: str, data: bytes):
        p = self.norm(path)
        if p in self.dirs:
            return 1, b"cat: Is a directory\n"
        if self.parent(p) not in self.dirs:
            return 1, b"cat: No such file or directory\n"
        self.files[p] = bytes(data)
        self.mtimes[p] = int(time.time())
        self.modes.setdefault(p, 0o644)
        return 0, b""


class _CmdOut(io.BytesIO):
    def __init__(self, data: bytes, rc: int):
        super().__init__(data)
        self.channel = self
        self._rc = rc

    def recv_exit_status(self):
        return self._rc


class _FakeChan:
    def __init__(self, fs: FakeFS):
        self.fs = fs
        self.cmd = ""
        self._buf = b""
        self._pos = 0
        self._err = b""
        self._rc = 0
        self._written = bytearray()
        self._done = True
        self.closed = False

    def settimeout(self, t):
        pass

    def exec_command(self, cmd):
        self.cmd = cmd
        if cmd.startswith("cat > "):
            self._mode = "w"
            self._target = cmd[len("cat > "):].strip()
            self._done = False
            self._buf = b""
        else:
            self._mode = "r"
            p = self._unquote(cmd[len("cat "):].strip())
            data, rc, err = self.fs.cat_read(p)
            self._buf = data
            self._pos = 0
            self._rc = rc
            self._err = err
            self._done = True

    @staticmethod
    def _unquote(tok: str) -> str:
        if tok.startswith("'") and tok.endswith("'"):
            return tok[1:-1].replace("'\\''", "'")
        return tok

    def makefile(self, mode=None, bufsize=-1):
        chan = self

        class _Reader:
            def read(self, n=-1):
                if n is None or n < 0:
                    out = chan._buf[chan._pos:]
                    chan._pos = len(chan._buf)
                    return out
                out = chan._buf[chan._pos:chan._pos + n]
                chan._pos += len(out)
                return out

            def close(self):
                pass

        return _Reader()

    def sendall(self, data: bytes):
        self._written.extend(data)

    def shutdown_write(self):
        if self._mode == "w":
            rc, err = self.fs.cat_write(self._unquote(self._target), bytes(self._written))
            self._rc = rc
            self._err = err
            self._done = True

    def exit_status_ready(self):
        return bool(self._done)

    def recv_exit_status(self):
        return self._rc

    def recv_stderr_ready(self):
        return bool(self._err)

    def recv_stderr(self, n=65536):
        out, self._err = self._err[:n], self._err[n:]
        return out

    def close(self):
        self.closed = True


class FakeClient:
    """最小 paramiko.SSHClient 替身：open_sftp 按脚本成功/失败；exec 由 FakeFS 解释。"""

    def __init__(self, fs: FakeFS, sftp_results=None):
        self.fs = fs
        self._sftp_results = list(sftp_results or [])  # None=成功；否则异常
        self.sftp_calls = 0
        self.closed = False

    def connect(self, **kw):
        pass

    def get_transport(self):
        return self

    def is_active(self):
        return not self.closed

    def is_authenticated(self):
        return not self.closed

    def set_keepalive(self, n):
        pass

    def open_sftp(self):
        self.sftp_calls += 1
        if self._sftp_results:
            nxt = self._sftp_results.pop(0)
            if nxt is not None:
                raise nxt
        else:
            raise paramiko.SSHException("EOF during negotiation")
        return object()  # native sftp marker

    def exec_command(self, cmd, timeout=None):
        rc, out, err = self.fs.run(cmd)
        return io.BytesIO(), _CmdOut(out, rc), io.BytesIO(err)

    def open_session(self, timeout=None):
        return _FakeChan(self.fs)

    def close(self):
        self.closed = True


def _install_factory(monkeypatch, client: FakeClient):
    monkeypatch.setattr(ssh, "_client_factory", lambda kw: client)


# ---------------- 集成测试 ----------------

def test_connect_exec_fallback_and_all_sftp_ops(client, tmp_path, monkeypatch):
    fs = FakeFS()
    fake = FakeClient(fs)
    _install_factory(monkeypatch, fake)

    r = client.post("/api/ssh/connect", json={"host": "10.0.0.9", "port": 22, "username": "root", "password": "pw"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["sftp"] is True and j["sftp_mode"] == "exec"
    assert j["sftp_error"] == "EOF during negotiation"
    assert fake.sftp_calls == 2  # 原生 SFTP 失败后重试一次，再降级
    sid = j["session_id"]
    try:
        # 会话列表暴露 sftp_mode
        ss = client.get("/api/ssh/sessions").json()
        assert ss["sessions"][0]["sftp"] is True and ss["sessions"][0]["sftp_mode"] == "exec"

        # 列目录
        r = client.post("/api/sftp/list", json={"session_id": sid, "path": "/"})
        assert r.status_code == 200, r.text
        files = {f["name"]: f for f in r.json()["files"]}
        assert set(files) == {"hello.txt", "docs"}
        assert files["docs"]["is_dir"] is True and files["docs"]["is_link"] is False
        assert files["hello.txt"]["size"] == len("hello from utw mock ssh server\n")
        assert files["hello.txt"]["mtime"] == 1700000300
        assert files["hello.txt"]["path"] == "/hello.txt"

        # 进入子目录 + 缺失目录报错
        r = client.post("/api/sftp/list", json={"session_id": sid, "path": "/docs"})
        assert [f["name"] for f in r.json()["files"]] == ["readme.md"]
        r = client.post("/api/sftp/list", json={"session_id": sid, "path": "/no/such"})
        assert r.status_code == 400 and r.json()["error"]

        # 读文本（含中文）
        fs.files["/docs/中文 说明.txt"] = "第一行\n第二行\n".encode("utf-8")
        fs.mtimes["/docs/中文 说明.txt"] = 1700000500
        r = client.get("/api/sftp/read-text", params={"session_id": sid, "path": "/docs/中文 说明.txt"})
        assert r.status_code == 200 and r.json()["text"] == "第一行\n第二行\n"

        # 写文本（新建 + 覆盖 + 乐观锁 sha256）
        r = client.post("/api/sftp/write-text", json={"session_id": sid, "path": "/docs/new.txt", "text": "aaa\n中文\n"})
        assert r.status_code == 200 and fs.files["/docs/new.txt"] == "aaa\n中文\n".encode("utf-8")
        import hashlib
        old_sha = hashlib.sha256("aaa\n中文\n".encode("utf-8")).hexdigest()
        r = client.post("/api/sftp/write-text", json={"session_id": sid, "path": "/docs/new.txt",
                                                      "text": "bbb", "expected_sha256": "0" * 64})
        assert r.status_code == 400 and "已被修改" in r.json()["error"]
        r = client.post("/api/sftp/write-text", json={"session_id": sid, "path": "/docs/new.txt",
                                                      "text": "bbb\n", "expected_sha256": old_sha})
        assert r.status_code == 200 and fs.files["/docs/new.txt"] == b"bbb\n"
        # 写入不存在的目录 → 明确报错
        r = client.post("/api/sftp/write-text", json={"session_id": sid, "path": "/no/dir.txt", "text": "x"})
        assert r.status_code == 400 and r.json()["error"]

        # mkdir / rename / chmod / delete
        r = client.post("/api/sftp/mkdir", json={"session_id": sid, "path": "/新建 目录"})
        assert r.status_code == 200 and "/新建 目录" in fs.dirs
        r = client.post("/api/sftp/mkdir", json={"session_id": sid, "path": "/新建 目录"})
        assert r.status_code == 400
        r = client.post("/api/sftp/rename", json={"session_id": sid, "src": "/新建 目录", "dst": "/renamed"})
        assert r.status_code == 200 and "/renamed" in fs.dirs and "/新建 目录" not in fs.dirs
        r = client.post("/api/sftp/chmod", json={"session_id": sid, "path": "/docs/new.txt", "mode": "755"})
        assert r.status_code == 200 and fs.modes["/docs/new.txt"] == 0o755
        r = client.post("/api/sftp/delete", json={"session_id": sid, "path": "/renamed", "is_dir": True})
        assert r.status_code == 200 and "/renamed" not in fs.dirs

        # 下载保存（v1.1.24 下载目录机制复用）
        dl_dir = tmp_path / "dl"
        client.post("/api/settings", json={"downloadDir": str(dl_dir)})
        r = client.post("/api/sftp/download-save", json={"session_id": sid, "path": "/hello.txt"})
        assert r.status_code == 200, r.text
        dj = r.json()
        assert dj["saved"] is True and dj["size"] == len(fs.files["/hello.txt"])
        assert open(dj["path"], "rb").read() == fs.files["/hello.txt"]

        # 打包 zip（目录 + 文件 + 中文）
        zf, cnt = ssh.sftp_zip(sid, ["/docs", "/hello.txt"], "pack")
        try:
            zf.seek(0)
            with zipfile.ZipFile(zf) as z:
                names = set(z.namelist())
                assert {"hello.txt", "docs/readme.md", "docs/new.txt", "docs/中文 说明.txt"} <= names
                assert z.read("hello.txt") == fs.files["/hello.txt"]
                assert z.read("docs/new.txt") == b"bbb\n"
        finally:
            zf.close()

        # 上传（字节 + 文件对象），并读回校验
        r = ssh.sftp_upload(sid, "/docs", [("up 1.bin", b"\x00\x01abc"), ("up2.txt", io.BytesIO(b"stream data"))], "up-1")
        assert r["ok"] is True and len(r["files"]) == 2
        assert fs.files["/docs/up 1.bin"] == b"\x00\x01abc" and fs.files["/docs/up2.txt"] == b"stream data"
        assert ssh.upload_progress("up-1")["state"] == "done"
        # 上传到不存在目录 → 失败并清理状态
        with pytest.raises(Exception) as ei:
            ssh.sftp_upload(sid, "/no/such", [("x.bin", b"1")], "up-2")
        assert "No such file" in str(ei.value) or "保存" in str(ei.value) or "cat" in str(ei.value).lower()
        assert ssh.upload_progress("up-2")["state"] == "error"

        # 递归删除（目录带文件）
        r = client.post("/api/sftp/delete", json={"session_id": sid, "path": "/docs", "is_dir": True})
        assert r.status_code == 200 and "/docs" not in fs.dirs and not any(k.startswith("/docs/") for k in fs.files)

        # 重连仍走 exec 兜底（工厂每次返回新客户端，共享同一虚拟文件系统）
        monkeypatch.setattr(ssh, "_client_factory", lambda kw: FakeClient(fs))
        r = client.post("/api/ssh/reconnect", json={"session_id": sid})
        assert r.status_code == 200 and r.json()["sftp_mode"] == "exec" and r.json()["sftp"] is True
        sid2 = r.json()["session_id"]
        assert client.post("/api/sftp/list", json={"session_id": sid2, "path": "/"}).status_code == 200
    finally:
        client.post("/api/settings", json={"downloadDir": ""})
        client.post("/api/ssh/disconnect", json={"session_id": ssh._active_id or sid})
        for s in list(ssh._sessions):
            ssh._sessions.pop(s, None)
        ssh._active_id = None


def test_connect_native_sftp_used_when_available(client, monkeypatch):
    fake = FakeClient(FakeFS(), sftp_results=[None])
    _install_factory(monkeypatch, fake)
    try:
        j = client.post("/api/ssh/connect", json={"host": "10.0.0.9", "username": "root", "password": "pw"}).json()
        assert j["sftp"] is True and j["sftp_mode"] == "sftp" and j["sftp_error"] is None
        assert fake.sftp_calls == 1
    finally:
        client.post("/api/ssh/disconnect", json={"session_id": ssh._active_id})
        ssh._active_id = None


def test_connect_retries_sftp_once_before_fallback(client, monkeypatch):
    fake = FakeClient(FakeFS(), sftp_results=[paramiko.SSHException("EOF during negotiation"), None])
    _install_factory(monkeypatch, fake)
    try:
        j = client.post("/api/ssh/connect", json={"host": "10.0.0.9", "username": "root", "password": "pw"}).json()
        assert j["sftp"] is True and j["sftp_mode"] == "sftp" and j["sftp_error"] is None
        assert fake.sftp_calls == 2
    finally:
        client.post("/api/ssh/disconnect", json={"session_id": ssh._active_id})
        ssh._active_id = None


def test_exec_unavailable_keeps_sftp_unavailable_error(client, monkeypatch):
    class DeadFake(FakeClient):
        def exec_command(self, cmd, timeout=None):
            return 127, b"", b"exec disabled\n"

    fake = DeadFake(FakeFS())
    _install_factory(monkeypatch, fake)
    try:
        j = client.post("/api/ssh/connect", json={"host": "10.0.0.9", "username": "root", "password": "pw"}).json()
        assert j["connected"] is True and j["sftp"] is False and j["sftp_mode"] is None
        assert j["sftp_error"] == "EOF during negotiation"
        sid = j["session_id"]
        r = client.post("/api/sftp/list", json={"session_id": sid, "path": "/"})
        assert r.status_code == 400 and "SFTP 不可用" in r.json()["error"]
    finally:
        client.post("/api/ssh/disconnect", json={"session_id": ssh._active_id})
        ssh._active_id = None


def test_execfs_ls_mode_when_stat_missing():
    fs = FakeFS(stat_ok=False)
    fake = FakeClient(fs)
    fs_impl = ExecFS(fake, encoding="utf-8", timeout=5)
    assert fs_impl.probe() is True
    assert fs_impl._ls_mode is True
    attrs = {a.filename: a for a in fs_impl.listdir_attr("/")}
    assert set(attrs) == {"hello.txt", "docs"}
    assert attrs["docs"].st_mode & stat.S_IFDIR
    assert attrs["hello.txt"].st_size == len(fs.files["/hello.txt"])
    st = fs_impl.stat("/docs/readme.md")
    assert st.st_size == len(fs.files["/docs/readme.md"]) and stat.S_ISREG(st.st_mode)
    with fs_impl.open("/hello.txt", "rb") as f:
        assert f.read() == fs.files["/hello.txt"]
    fs_impl.mkdir("/lsdir")
    fs_impl.rename("/lsdir", "/lsdir2")
    fs_impl.chmod("/lsdir2", 0o750)
    assert fs.modes["/lsdir2"] == 0o750
    fs_impl.rmdir("/lsdir2")
    assert fs_impl.probe is not None  # sanity


def test_execfs_direct_errors_and_quoting():
    fs = FakeFS()
    fs.files["/it's a file.txt"] = b"quoted"
    fake = FakeClient(fs)
    ef = ExecFS(fake, encoding="utf-8", timeout=5)
    assert ef.probe() is True and ef._ls_mode is False
    names = {a.filename for a in ef.listdir_attr("/")}
    assert "it's a file.txt" in names
    with ef.open("/it's a file.txt", "rb") as f:
        assert f.read() == b"quoted"
    with pytest.raises(OSError):
        ef.stat("/missing")
    with pytest.raises(OSError):
        ef.listdir_attr("/missing-dir")
    with pytest.raises(OSError):
        ef.mkdir("/docs")
    with pytest.raises(OSError):
        ef.open("/missing.txt", "rb").read()
    with pytest.raises(OSError):
        with ef.open("/no/dir/x.txt", "wb") as w:
            w.write(b"data")
    # 读取 8MB 级流式分段（模拟下载 read(65536) 循环）
    big = os.urandom(200000)
    fs.files["/big.bin"] = big
    with ef.open("/big.bin", "rb") as f:
        chunks = []
        while True:
            c = f.read(65536)
            if not c:
                break
            chunks.append(c)
    assert b"".join(chunks) == big
    # 不支持的模式
    with pytest.raises(OSError):
        ef.open("/x", "r+b")
    # 关闭后 close 幂等
    ef.close()


def test_readonly_mode_blocks_execfs_writes_but_allows_download(client, tmp_path, monkeypatch):
    fake = FakeClient(FakeFS())
    _install_factory(monkeypatch, fake)
    client.post("/api/audit/readonly", json={"readonly": True})
    try:
        j = client.post("/api/ssh/connect", json={"host": "10.0.0.9", "username": "root", "password": "pw"}).json()
        sid = j["session_id"]
        assert j["sftp_mode"] == "exec"
        r = client.post("/api/sftp/mkdir", json={"session_id": sid, "path": "/ro-new"})
        assert r.status_code == 400 and "只读模式" in r.json()["error"]
        r = client.post("/api/sftp/write-text", json={"session_id": sid, "path": "/hello.txt", "text": "x"})
        assert r.status_code == 400 and "只读模式" in r.json()["error"]
        # 纯读取的下载与打包放行
        dl = tmp_path / "ro"
        client.post("/api/settings", json={"downloadDir": str(dl)})
        r = client.post("/api/sftp/download-save", json={"session_id": sid, "path": "/hello.txt"})
        assert r.status_code == 200 and r.json()["saved"] is True
        assert client.post("/api/sftp/list", json={"session_id": sid, "path": "/"}).status_code == 200
    finally:
        client.post("/api/audit/readonly", json={"readonly": False})
        client.post("/api/settings", json={"downloadDir": ""})
        client.post("/api/ssh/disconnect", json={"session_id": ssh._active_id})
        ssh._active_id = None
