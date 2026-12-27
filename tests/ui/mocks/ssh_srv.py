# -*- coding: utf-8 -*-
"""本地 SSH/SFTP 测试服务（paramiko）：账号 test / test123，端口 2222。

仅用于本机自动化验证，支持：密码认证、exec、交互 shell、SFTP 文件操作。
SFTP 根目录：./sftp_root（随脚本自动初始化）。
"""
import base64
import os
import posixpath
import re
import shutil
import socket
import stat as stat_module
import subprocess
import threading
import time

import paramiko
from paramiko import (
    AUTH_FAILED,
    AUTH_SUCCESSFUL,
    OPEN_SUCCEEDED,
    SFTP_FAILURE,
    SFTP_NO_SUCH_FILE,
    SFTP_OK,
    SFTP_PERMISSION_DENIED,
    SFTPAttributes,
    SFTPHandle,
    SFTPServer,
    SFTPServerInterface,
)

HOST, PORT = "127.0.0.1", int(os.environ.get("UTW_MOCK_PORT") or 2222)
USER, PASSWORD = "test", "test123"
# v1.1.25：可指定独立根目录，并模拟没有 SFTP 子系统（Dropbear/BusyBox 类设备）的 sshd
ROOT = os.path.abspath(os.environ.get("UTW_MOCK_ROOT") or os.path.join(os.path.dirname(__file__), "sftp_root"))
NO_SFTP = (os.environ.get("UTW_MOCK_NO_SFTP") or "").strip().lower() in ("1", "true", "yes", "on")


def _first_word(text):
    """解析 shell 文本的第一个单词（支持 POSIX 单引号与 '\'' 转义）。"""
    i, n, out = 0, len(text), []
    while i < n and text[i].isspace():
        i += 1
    while i < n:
        c = text[i]
        if c.isspace():
            break
        if c == "'":
            i += 1
            while i < n and text[i] != "'":
                out.append(text[i]); i += 1
            i += 1
        elif c == '"':
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    i += 1
                out.append(text[i]); i += 1
            i += 1
        elif c == "\\" and i + 1 < n:
            i += 1; out.append(text[i]); i += 1
        else:
            out.append(c); i += 1
    return "".join(out)


def _shell_words(text):
    """把简单命令拆成参数列表（支持单/双引号与反斜杠转义）。"""
    out, i, n = [], 0, len(text)
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        buf = []
        while i < n and not text[i].isspace():
            c = text[i]
            if c == "'":
                i += 1
                while i < n and text[i] != "'":
                    buf.append(text[i]); i += 1
                i += 1
            elif c == '"':
                i += 1
                while i < n and text[i] != '"':
                    if text[i] == "\\" and i + 1 < n:
                        i += 1
                    buf.append(text[i]); i += 1
                i += 1
            elif c == "\\" and i + 1 < n:
                i += 1; buf.append(text[i]); i += 1
            else:
                buf.append(c); i += 1
        out.append("".join(buf))
    return out


def _init_root():
    # 每次启动重置为固定夹具，避免上次测试残留目录影响用例
    shutil.rmtree(ROOT, ignore_errors=True)
    os.makedirs(os.path.join(ROOT, "docs"), exist_ok=True)
    with open(os.path.join(ROOT, "hello.txt"), "w", encoding="utf-8") as f:
        f.write("hello from utw mock ssh server\n")
    with open(os.path.join(ROOT, "docs", "readme.md"), "w", encoding="utf-8") as f:
        f.write("# 文档\n初始内容\n")


def _local(remote: str) -> str:
    p = posixpath.normpath("/" + (remote or "/"))
    local = os.path.abspath(os.path.join(ROOT, p.lstrip("/")))
    if local != ROOT and not local.startswith(ROOT + os.sep):
        raise PermissionError("outside root")
    return local


class _Handle(SFTPHandle):
    def __init__(self, path, flags, mode):
        super().__init__(flags)
        self.path = path
        if flags & os.O_RDWR:
            fmode = "r+b" if os.path.exists(path) else "w+b"
        elif flags & os.O_WRONLY:
            if flags & os.O_APPEND:
                fmode = "ab"
            else:
                fmode = "wb"
        else:
            fmode = "rb"
        if (flags & os.O_CREAT) and not os.path.exists(path):
            fmode = fmode.replace("r", "w")
        self.f = open(path, fmode)
        if (flags & os.O_CREAT) and mode:
            try:
                os.chmod(path, mode & 0o777)
            except OSError:
                pass

    def read(self, offset, length):
        try:
            self.f.seek(offset)
            return self.f.read(length)
        except OSError:
            return SFTP_FAILURE

    def write(self, offset, data):
        try:
            self.f.seek(offset)
            self.f.write(data)
            self.f.flush()
            return SFTP_OK
        except OSError:
            return SFTP_FAILURE

    def stat(self):
        try:
            return SFTPAttributes.from_stat(os.stat(self.path), self.path)
        except OSError:
            return SFTP_NO_SUCH_FILE

    def chattr(self, attr):
        try:
            if attr.st_mode is not None:
                os.chmod(self.path, attr.st_mode & 0o777)
            return SFTP_OK
        except OSError:
            return SFTP_FAILURE

    def close(self):
        try:
            self.f.close()
        except OSError:
            pass


class StubSFTPServer(SFTPServerInterface):
    def _attrs(self, name, path):
        st = os.stat(path)
        a = SFTPAttributes.from_stat(st, name)
        return a

    def list_folder(self, path):
        try:
            local = _local(path)
            out = []
            for n in os.listdir(local):
                out.append(self._attrs(n, os.path.join(local, n)))
            return out
        except FileNotFoundError:
            return SFTP_NO_SUCH_FILE
        except PermissionError:
            return SFTP_PERMISSION_DENIED
        except OSError:
            return SFTP_FAILURE

    def stat(self, path):
        try:
            return SFTPAttributes.from_stat(os.stat(_local(path)))
        except FileNotFoundError:
            return SFTP_NO_SUCH_FILE
        except OSError:
            return SFTP_FAILURE

    def lstat(self, path):
        try:
            return SFTPAttributes.from_stat(os.lstat(_local(path)))
        except FileNotFoundError:
            return SFTP_NO_SUCH_FILE
        except OSError:
            return SFTP_FAILURE

    def open(self, path, flags, attr):
        try:
            local = _local(path)
            mode = getattr(attr, "st_mode", None) or 0o644
            h = _Handle(local, flags, mode)
            h.filename = path
            return h
        except FileNotFoundError:
            return SFTP_NO_SUCH_FILE
        except PermissionError:
            return SFTP_PERMISSION_DENIED
        except OSError:
            return SFTP_FAILURE

    def remove(self, path):
        try:
            os.remove(_local(path))
            return SFTP_OK
        except FileNotFoundError:
            return SFTP_NO_SUCH_FILE
        except OSError:
            return SFTP_FAILURE

    def rename(self, oldpath, newpath):
        try:
            os.replace(_local(oldpath), _local(newpath))
            return SFTP_OK
        except FileNotFoundError:
            return SFTP_NO_SUCH_FILE
        except OSError:
            return SFTP_FAILURE

    def posix_rename(self, oldpath, newpath):
        return self.rename(oldpath, newpath)

    def mkdir(self, path, attr):
        try:
            os.mkdir(_local(path))
            return SFTP_OK
        except FileExistsError:
            return SFTP_FAILURE
        except OSError:
            return SFTP_PERMISSION_DENIED

    def rmdir(self, path):
        try:
            os.rmdir(_local(path))
            return SFTP_OK
        except OSError:
            return SFTP_FAILURE

    def chattr(self, path, attr):
        try:
            local = _local(path)
            if attr.st_mode is not None:
                os.chmod(local, attr.st_mode & 0o777)
            return SFTP_OK
        except OSError:
            return SFTP_FAILURE

    def canonicalize(self, path):
        if not path:
            return "/"
        return posixpath.normpath("/" + path.lstrip("/"))


class Server(paramiko.ServerInterface):
    def __init__(self):
        self.event = threading.Event()

    def check_auth_password(self, username, password):
        if username == USER and password == PASSWORD:
            return AUTH_SUCCESSFUL
        return AUTH_FAILED

    def get_allowed_auths(self, username):
        return "password"

    def check_channel_request(self, kind, chanid):
        return OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        threading.Thread(target=self._exec, args=(channel, command), daemon=True).start()
        return True

    def check_channel_subsystem_request(self, channel, name):
        if NO_SFTP and name == "sftp":
            # v1.1.25：模拟 Dropbear/BusyBox 类无 sftp-server 的 sshd——子系统请求先被受理，
            # 随后会话立刻关闭，客户端 paramiko 读到 EOF 报 "EOF during negotiation"
            def _close_later():
                time.sleep(0.03)
                try:
                    channel.close()
                except Exception:
                    pass
            threading.Thread(target=_close_later, daemon=True).start()
            return True
        return super().check_channel_subsystem_request(channel, name)

    @staticmethod
    def _fs_reply(chan, rc=0, out=b"", err=b""):
        try:
            if out:
                chan.sendall(out)
            if err:
                chan.sendall_stderr(err)
            chan.send_exit_status(rc)
        except Exception:
            pass

    def _exec_fs_cmd(self, chan, cmd):
        """v1.1.25：模拟无 SFTP 设备的命令通道文件操作（ls/stat/cat/mv/rm/mkdir/chmod）。

        命令格式与 backend/app/services/exec_fs.py 的 ExecFS 一致，直接操作 ROOT 下的本地目录。
        返回 True 表示已处理（调用方不再走真实 subprocess）。
        """
        c = cmd.strip()
        if c == "echo utw-exec-ok":
            self._fs_reply(chan, 0, b"utw-exec-ok\n")
            return True
        if c.startswith("cd ") and "for f in * .[!.]* ..?*" in c:
            d = _first_word(c[3:])
            try:
                local = _local(d)
                if not os.path.isdir(local):
                    raise FileNotFoundError(d)
                for name in sorted(os.listdir(local)):
                    st = os.lstat(os.path.join(local, name))
                    line = f"{stat_module.filemode(st.st_mode)}|{st.st_size}|{int(st.st_mtime)}|./{name}\n"
                    chan.sendall(line.encode("utf-8"))
                chan.send_exit_status(0)
            except Exception as e:  # noqa: BLE001
                self._fs_reply(chan, 3, err=f"cd: can't cd to {d}: {e}\n".encode("utf-8", "replace"))
            return True
        if c.startswith("stat ") and "-c" in c:
            words = _shell_words(c)
            follow = "-L" in words
            args = [w for w in words[1:] if not w.startswith("-")]
            if len(args) >= 2:
                path_arg = args[-1]
                try:
                    local = _local(path_arg)
                    st = os.stat(local) if follow else os.lstat(local)
                    line = f"{stat_module.filemode(st.st_mode)}|{st.st_size}|{int(st.st_mtime)}|{path_arg}\n"
                    chan.sendall(line.encode("utf-8"))
                    chan.send_exit_status(0)
                except Exception as e:  # noqa: BLE001
                    self._fs_reply(chan, 1, err=f"stat: cannot stat '{path_arg}': {e}\n".encode("utf-8", "replace"))
                return True
        if c.startswith("cat > "):
            path_arg = _first_word(c[6:])
            try:
                local = _local(path_arg)
                data = b""
                while True:
                    chunk = chan.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                with open(local, "wb") as f:
                    f.write(data)
                chan.send_exit_status(0)
            except Exception as e:  # noqa: BLE001
                self._fs_reply(chan, 1, err=f"cat: {path_arg}: {e}\n".encode("utf-8", "replace"))
            return True
        if c.startswith("cat ") and not c[4:].lstrip().startswith("<"):  # `cat < 文件` 交给下方的下载分支
            path_arg = _first_word(c[4:])
            try:
                local = _local(path_arg)
                if os.path.isdir(local):
                    raise IsADirectoryError(path_arg)
                with open(local, "rb") as f:
                    data = f.read()
                if data:
                    chan.sendall(data)
                chan.send_exit_status(0)
            except Exception as e:  # noqa: BLE001
                self._fs_reply(chan, 1, err=f"cat: {path_arg}: {e}\n".encode("utf-8", "replace"))
            return True
        for prefix, op in (("mkdir ", "mkdir"), ("rmdir ", "rmdir"), ("rm ", "rm"), ("mv ", "mv"), ("chmod ", "chmod")):
            if c.startswith(prefix):
                words = _shell_words(c[len(prefix):])
                try:
                    if op == "mkdir":
                        path_arg = words[-1] if words else ""
                        local = _local(path_arg)
                        if os.path.exists(local):
                            raise FileExistsError(path_arg)
                        os.mkdir(local)
                    elif op == "rmdir":
                        path_arg = words[-1] if words else ""
                        os.rmdir(_local(path_arg))
                    elif op == "rm":
                        path_arg = words[-1] if words else ""
                        local = _local(path_arg)
                        if os.path.isdir(local):
                            raise IsADirectoryError(path_arg)
                        os.remove(local)
                    elif op == "mv":
                        if len(words) < 2:
                            raise ValueError("missing operand")
                        src, dst = _local(words[-2]), _local(words[-1])
                        if os.path.isdir(dst):
                            dst = os.path.join(dst, os.path.basename(src))
                        os.replace(src, dst)
                    elif op == "chmod":
                        mode_s, path_arg = words[0], words[-1]
                        os.chmod(_local(path_arg), int(mode_s, 8))
                    chan.send_exit_status(0)
                except Exception as e:  # noqa: BLE001
                    self._fs_reply(chan, 1, err=f"{op}: {e}\n".encode("utf-8", "replace"))
                return True
        return False

    def _exec(self, chan, command):
        try:
            time.sleep(0.05)  # 等 transport 先发出 CHANNEL_SUCCESS（快速回复时避免竞态关闭）
            cmd = command.decode("utf-8", "replace")
            if self._exec_fs_cmd(chan, cmd):
                time.sleep(0.05)
                return
            # v1.1.23：命令通道下载（终端 sz 接管）——在本机 mock 中模拟远端读取。
            # v1.1.26：按精简 BusyBox 设备处理——有 wc / cat、没有 base64（base64 一律 127），验证不依赖 base64。
            m = re.match(r"^(wc -c|base64|cat) < (.+)$", cmd)
            if m:
                op, rel = m.group(1), _shell_words(m.group(2))[0] if _shell_words(m.group(2)) else ""
                if op == "base64":
                    chan.sendall(b"sh: base64: not found\n")
                    chan.send_exit_status(127)
                    return
                local = os.path.abspath(os.path.join(ROOT, rel.lstrip("/")))
                if not (local == ROOT or local.startswith(ROOT + os.sep)) or not os.path.isfile(local):
                    chan.sendall(b"No such file or directory\n")
                    chan.send_exit_status(1)
                    return
                with open(local, "rb") as fh:
                    data = fh.read()
                chan.sendall((f"{len(data)}\n").encode() if op == "wc -c" else data)
                chan.send_exit_status(0)
                return
            r = subprocess.run(cmd, shell=True, capture_output=True, timeout=20, cwd=ROOT)
            if r.stdout:
                chan.sendall(r.stdout)
            if r.stderr:
                chan.sendall(r.stderr)
            chan.send_exit_status(r.returncode)
        except Exception as e:  # noqa: BLE001
            try:
                chan.sendall(f"error: {e}\n".encode())
                chan.send_exit_status(1)
            except Exception:
                pass
        finally:
            try:
                chan.close()
            except Exception:
                pass

    def check_channel_pty_request(self, channel, term, width, height, pixelwidth, pixelheight, modes):
        return True

    def check_channel_shell_request(self, channel):
        threading.Thread(target=self._shell, args=(channel,), daemon=True).start()
        return True

    def _shell(self, chan):
        prompt = b"test@utw-mock:~$ "
        buf = b""
        hist: list = []   # 已执行命令（v1.1.26：模拟 shell 历史）
        esc = 0           # 转义序列解析状态：0 普通 / 1 已见 ESC / 2 已见 ESC[
        chan.sendall(b"Welcome to utw mock ssh server\r\n" + prompt)
        try:
            while True:
                data = chan.recv(1024)
                if not data:
                    break
                for b in data:
                    ch = bytes([b])
                    if esc == 1:
                        esc = 2 if ch == b"[" else 0
                        continue
                    if esc == 2:
                        # ↑（ESC [ A）：重新显示上一条已执行命令（busybox ash 的历史回调行为）
                        if ch == b"A" and hist:
                            buf = hist[-1].encode()
                            chan.sendall(b"\x1b[K" + prompt + buf)
                        esc = 0
                        continue
                    if ch == b"\x1b":
                        esc = 1
                        continue
                    if ch == b"\r" or ch == b"\n":
                        chan.sendall(b"\r\n")
                        cmd = buf.decode("utf-8", "replace").strip()
                        buf = b""
                        if cmd:
                            hist.append(cmd)
                        if cmd in ("exit", "logout"):
                            chan.sendall(b"bye\r\n")
                            chan.close()
                            return
                        if cmd:
                            try:
                                r = subprocess.run(cmd, shell=True, capture_output=True, timeout=10, cwd=ROOT)
                                out = (r.stdout or b"") + (r.stderr or b"")
                                out = out.replace(b"\n", b"\r\n").replace(b"\r\r\n", b"\r\n")
                                chan.sendall(out)
                            except Exception as e:  # noqa: BLE001
                                chan.sendall(f"error: {e}\r\n".encode())
                        chan.sendall(prompt)
                    elif ch in (b"\x7f", b"\x08"):
                        if buf:
                            buf = buf[:-1]
                            chan.sendall(b"\x08 \x08")
                    elif ch == b"\x15":
                        # v1.1.23：Ctrl+U 清行（终端 sz 接管后清掉 shell 行缓冲并重绘提示符）
                        buf = b""
                        chan.sendall(b"\r" + prompt)
                    elif ch == b"\x03":
                        buf = b""
                        chan.sendall(b"^C\r\n" + prompt)
                    else:
                        buf += ch
                        chan.sendall(ch)
        except Exception:
            pass
        finally:
            try:
                chan.close()
            except Exception:
                pass


def handle_client(conn):
    transport = paramiko.Transport(conn)
    if not NO_SFTP:
        transport.set_subsystem_handler("sftp", SFTPServer, StubSFTPServer)
    transport.add_server_key(HOST_KEY)
    transport.start_server(server=Server())
    while transport.is_active():
        time.sleep(0.3)


def main():
    _init_root()
    global HOST_KEY
    HOST_KEY = paramiko.RSAKey.generate(2048)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((HOST, PORT))
    srv.listen(20)
    print(f"ssh/sftp mock on {HOST}:{PORT} user={USER} pass={PASSWORD} root={ROOT} no_sftp={NO_SFTP}", flush=True)
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=handle_client, args=(conn,), daemon=True).start()


HOST_KEY = None

if __name__ == "__main__":
    main()
