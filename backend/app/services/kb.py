# -*- coding: utf-8 -*-
"""诊断知识库：内置常见故障条目 + 用户自建条目；支持关键词检索与场景失败自动匹配。"""
from __future__ import annotations

import re
import time

from ..contract import fail, ok
from ..store import kb_items, save_kb_items

PROTOCOLS = ("ssh", "modbus", "s7", "serial", "http", "any")

# 内置条目：(key, title, protocol, symptoms, cause, remedy, tags, keywords)
_BUILTIN: list[tuple] = [
    (
        "ssh-timeout", "SSH 连接超时", "ssh",
        "连接超时、迟迟没有反应，最后报 timed out",
        "网络不通、主机不在线、22 端口被防火墙拦截，或 IP 填错",
        "先 ping 主机；再用 Test-NetConnection 主机 -Port 22（或 telnet 主机 22）确认端口可达；检查交换机/防火墙策略",
        "超时,timeout,连不上,22",
        ["超时", "timed out", "timeout", "无法连接", "连接失败"],
    ),
    (
        "ssh-auth", "SSH 认证失败（用户名/密码/密钥）", "ssh",
        "提示 Authentication failed、Permission denied、密码错误、publickey",
        "用户名或密码错误；密钥未加载或口令不对；服务器禁用了密码登录",
        "核对用户名和密码（注意大小写）；用 ssh -v 用户@主机 看协商过程；检查 /etc/ssh/sshd_config 的 PasswordAuthentication 与 authorized_keys 权限（700/600）",
        "认证,密码,密钥,auth,failed",
        ["authentication", "认证失败", "permission denied", "密码", "publickey", "auth"],
    ),
    (
        "ssh-refused", "SSH 连接被拒绝", "ssh",
        "报 Connection refused / 目标计算机积极拒绝",
        "sshd 服务未运行，或端口不是 22",
        "在设备上执行 systemctl status sshd 查看服务状态；确认端口号（Port 配置项）后重试",
        "refused,拒绝,端口",
        ["refused", "拒绝", "actively refused"],
    ),
    (
        "ssh-hostkey", "SSH 主机密钥/指纹不匹配", "ssh",
        "REMOTE HOST IDENTIFICATION HAS CHANGED、Host key verification failed",
        "设备重装系统或更换主机后主机密钥变了",
        "确认是预期的设备变更后，执行 ssh-keygen -R 主机 清除旧记录，或删除 known_hosts 中对应行再连接",
        "hostkey,指纹,known_hosts",
        ["host key", "identification has changed", "指纹", "hostkey", "known_hosts"],
    ),
    (
        "ssh-reset", "SSH 连接被重置或中途断开", "ssh",
        "Connection reset by peer、连接被断开、终端突然退出",
        "网络抖动、空闲超时被设备/防火墙踢掉，或设备重启",
        "检查网线/无线信号；开启本工具的「断线自动重连」；可在设备 sshd_config 配置 ClientAliveInterval 保持会话",
        "reset,断开,中断,重连",
        ["reset", "断开", "中断", "broken pipe", "closed"],
    ),
    (
        "ssh-sftp", "SFTP 无法使用（子系统未启用）", "ssh",
        "能连上终端，但文件管理打不开；subsystem request failed / SFTP 不可用",
        "服务器 sshd 未启用 sftp 子系统",
        "在 sshd_config 确认有 Subsystem sftp 配置；若设备受限，只能继续用终端和命令传输文件",
        "sftp,子系统,文件",
        ["sftp", "subsystem", "子系统"],
    ),
    (
        "modbus-timeout", "Modbus 连接/读取超时", "modbus",
        "连接失败超时、读取无响应 timed out",
        "IP/端口不对、设备不在线、502 端口被防火墙拦截、从站号（单元 ID）不匹配或 RS485 接线问题",
        "ping 设备并确认 502 端口可达；核对从站号（单元 ID）；RTU 核对串口号、波特率、校验位和 A/B 线",
        "超时,timeout,单元,从站,502",
        ["超时", "timed out", "timeout", "无响应", "no response"],
    ),
    (
        "modbus-addr", "Modbus 非法数据地址（异常码 02）", "modbus",
        "读取报异常 Illegal data address、异常码 02、设备返回异常",
        "寄存器地址超出设备支持范围，或把 4xxxx 的展示地址当成了协议地址",
        "核对设备手册的寄存器表：协议里的起始地址通常要减去 40001 偏移；确认该点位类型（保持/输入寄存器、线圈/离散输入）是否用对",
        "地址,异常,illegal,02",
        ["illegal", "非法", "异常", "exception", "地址"],
    ),
    (
        "modbus-value", "Modbus 写值被拒绝或数值越界", "modbus",
        "写入失败：寄存器值需在 0~65535 之间、布尔值才能写线圈",
        "寄存器只能写 0~65535 的整数；线圈只能写 0/1 或 true/false",
        "寄存器值先换算成无符号 16 位整数再写（负数要转补码）；线圈用 1/0",
        "写入,越界,值",
        ["寄存器值", "越界", "只能是", "写入失败"],
    ),
    (
        "modbus-refused", "Modbus 连接被拒绝", "modbus",
        "Connection refused、目标计算机积极拒绝",
        "设备未开启 Modbus TCP 服务，或端口不是 502",
        "确认设备已启用 Modbus TCP；核对端口；确认没有其它软件占用同一连接",
        "refused,拒绝",
        ["refused", "拒绝", "actively refused"],
    ),
    (
        "modbus-rtu", "Modbus RTU 无响应 / CRC 错误", "modbus",
        "串口能打开但读写超时、CRC 校验失败、乱码",
        "串口参数与从站不一致（波特率/数据位/校验/停止位），A/B 线接反，缺终端电阻，或从站号不对",
        "逐项核对串口参数为 8N1/9600 等设备默认值；交换 A/B 线试试；短距离直连排除干扰；确认从站号",
        "rtu,串口,crc,无响应",
        ["crc", "rtu", "无响应", "校验"],
    ),
    (
        "s7-connect", "S7 连接失败 / 超时", "s7",
        "连接失败、超时、ISO on TCP 连不上",
        "PLC 的 IP/端口（102）不对；机架号/槽号填错；S7-1200/1500 未开启 PUT/GET 通信访问",
        "确认 PLC IP 且 102 端口可达；S7-1200/1500 机架 0 槽 1，S7-300/400 机架 0 槽 2；在 TIA Portal「防护与安全 → 连接机制」勾选「允许来自远程对象的 PUT/GET 通信访问」",
        "连接,超时,102,机架,槽,put/get",
        ["超时", "timeout", "连接失败", "connection", "refused", "拒绝", "102"],
    ),
    (
        "s7-area", "S7 读取失败（DB 块/地址区域错误）", "s7",
        "读取失败：DB 不存在、长度越界、区域访问错误",
        "DB 编号不存在，DB 被设为「优化的块访问」导致无法按绝对地址访问，或偏移/长度超出 DB 大小",
        "在 TIA Portal 的 DB 属性中取消勾选「优化的块访问」并重新下载；核对 DB 号、偏移与读取长度；地址格式如 DB1.DBX0.0 / DB1.DBB0 / DB1.DBW0 / DB1.DBD0",
        "db,地址,区域,读取失败",
        ["db", "地址", "读取失败", "区域", "范围", "越界", "不存在"],
    ),
    (
        "s7-write", "S7 写入失败 / 被拒绝", "s7",
        "写入失败、拒绝访问、写不进去",
        "DB 或点位不可写；PLC 处于写保护；本工具开启了只读模式；数据类型与写入值不匹配",
        "确认 DB 未被写保护；检查审计页面是否开启了只读模式；核对写入类型（BOOL/INT/WORD/REAL）和数值格式",
        "写入,拒绝,只读",
        ["写入", "write", "拒绝", "只读", "access"],
    ),
    (
        "serial-open", "串口打开失败（被占用/拒绝访问）", "serial",
        "串口打开失败：Access is denied、PermissionError、拒绝访问、端口被占用",
        "该 COM 口正被其它软件（调试助手、组态软件、驱动工具）占用，或当前用户无权限",
        "关闭占用该串口的其它程序后重试；拔插设备后在设备管理器确认 COM 口号；必要时以管理员身份运行",
        "串口,占用,打开失败,access,denied",
        ["拒绝访问", "access is denied", "permissionerror", "占用", "打开失败", "串口打开失败"],
    ),
    (
        "serial-notfound", "找不到串口 / 设备未识别", "serial",
        "串口打开失败：找不到文件、系统找不到指定的文件、FileNotFoundError、串口不存在",
        "USB 转串口设备松动或未装驱动，COM 口号变了",
        "重新插拔设备，在设备管理器「端口 (COM 和 LPT)」确认实际的 COM 号，安装对应芯片（CH340/CP2102/FTDI/PL2303）驱动",
        "找不到,不存在,com,驱动",
        ["找不到", "不存在", "filenotfound", "no such", "port"],
    ),
    (
        "serial-garbled", "串口收到乱码", "serial",
        "收到的是乱码、问号或不可打印字符",
        "波特率/数据位/校验位/停止位与设备不一致，或字符编码不对",
        "核对设备通信参数（常见 9600 8N1、115200 8N1）；尝试切换 GBK/UTF-8 编码；二进制协议请切到 HEX 显示",
        "乱码,编码,波特率",
        ["乱码", "编码", "decode", "utf-8", "gbk"],
    ),
    (
        "http-cert", "HTTP 证书校验失败（自签名证书）", "http",
        "SSL: CERTIFICATE_VERIFY_FAILED、certificate verify failed、证书错误",
        "现场设备/RCS 多用自签名证书，默认校验通不过",
        "勾选「跳过证书校验」后重试；确认访问地址与证书域名/IP 是否一致",
        "证书,ssl,cert,证书校验",
        ["certificate", "证书", "ssl", "tls", "verify failed"],
    ),
    (
        "http-connect", "HTTP 无法连接 / 超时 / 被拒绝", "http",
        "ConnectTimeout、连接超时、Connection refused、请求失败连不上",
        "地址或端口不对、本机 IP 未加入 RCS 白名单、网络不通或服务未启动",
        "先确认 RCS 的 IP 与端口；确认本机 IP 已加入 RCS 白名单；在同一台机器上用 ping / curl 验证连通性；确认基础路径（如 /rcs/rtas）是否填写正确",
        "超时,连接,白名单,refused",
        ["超时", "timeout", "timed out", "refused", "拒绝", "白名单", "connect", "无法连接"],
    ),
    (
        "http-auth", "HTTP 401 / 403 未授权", "http",
        "返回 401 Unauthorized、403 Forbidden",
        "缺少鉴权头/Token，或来源 IP 未授权",
        "核对请求头（如 Authorization、X-lr-version）；确认 RCS 侧白名单与账号权限",
        "401,403,未授权,鉴权",
        ["401", "403", "unauthorized", "forbidden", "未授权", "鉴权"],
    ),
    (
        "http-404", "HTTP 404 / 405（路径或方法不对）", "http",
        "返回 404 Not Found、405 Method Not Allowed",
        "基础路径或接口路径拼错，或请求方法用错",
        "核对基础路径（如 /rcs/rtas）与接口路径是否拼对；确认请求方法（GET/POST/PUT/DELETE）与接口文档一致",
        "404,405,路径,方法",
        ["404", "405", "not found", "method not allowed", "路径", "方法"],
    ),
    (
        "http-rcs-header", "RCS 接口缺少 request-id / 版本头", "http",
        "返回缺少 X-lr-request-id、X-lr-version 等必填头或请求被拒",
        "RCS 国标接口要求每次请求带唯一 X-lr-request-id，以及 X-lr-version: 4.1",
        "保持「自动 request-id」勾选，请求头带上 X-lr-version: 4.1 与 Content-Type: application/json；验证码/鉴权按文档补充",
        "request-id,x-lr,头,header",
        ["request-id", "request_id", "x-lr", "缺少", "header", "请求头"],
    ),
    (
        "readonly", "写入被只读模式拦截", "any",
        "提示「当前为只读模式，已拦截写入操作」",
        "审计页开启了只读模式，所有写入/发送类操作都会被拦截",
        "到「审计」页面关闭只读模式后再操作",
        "只读,拦截,readonly",
        ["只读模式", "readonly", "拦截"],
    ),
]

_BUILTIN_PREFIX = "builtin-"


def _builtin_public(b: tuple) -> dict:
    key, title, protocol, symptoms, cause, remedy, tags, _kw = b
    return {
        "id": _BUILTIN_PREFIX + key,
        "title": title,
        "protocol": protocol,
        "symptoms": symptoms,
        "cause": cause,
        "remedy": remedy,
        "tags": tags,
        "builtin": 1,
    }


def _keywords_of(b: tuple) -> list[str]:
    return [str(k).lower() for k in b[7] if k]


_CJK_RUN = re.compile(r"[\u4e00-\u9fa5]{2,}")


def _user_keywords(e: dict) -> list[str]:
    raw = " ".join(str(e.get(k, "")) for k in ("title", "symptoms", "cause", "remedy", "tags"))
    parts = re.split(r"[\s,，、;；/|()（）\[\]【】:：.。!?！？]+", raw)
    kws = [p.lower() for p in parts if len(p) >= 2]
    # 中文长串补充 2 字切片，便于「我的超时处理」也能命中「又超时了」
    for run in _CJK_RUN.findall(raw):
        for i in range(len(run) - 1):
            kws.append(run[i:i + 2].lower())
    return list(dict.fromkeys(k for k in kws if len(k) >= 2))


def _public(e: dict) -> dict:
    return {
        "id": e.get("id"),
        "title": e.get("title", ""),
        "protocol": e.get("protocol", "any"),
        "symptoms": e.get("symptoms", ""),
        "cause": e.get("cause", ""),
        "remedy": e.get("remedy", ""),
        "tags": e.get("tags", ""),
        "builtin": int(e.get("builtin") or 0),
        "updated_at": e.get("updated_at", 0),
    }


def _all_public() -> list[dict]:
    items = [_builtin_public(b) for b in _BUILTIN]
    for e in kb_items():
        if isinstance(e, dict):
            items.append(_public(e))
    return items


def list_entries(q: str = "", protocol: str = "", limit: int = 200) -> dict:
    items = _all_public()
    proto = (protocol or "").strip().lower()
    if proto and proto not in ("all", "any-all"):
        if proto == "any":
            items = [e for e in items if e["protocol"] == "any"]
        else:
            items = [e for e in items if e["protocol"] in (proto, "any")]
    kw = (q or "").strip().lower()
    if kw:
        terms = [t for t in re.split(r"\s+", kw) if t]
        def hit(e: dict) -> bool:
            hay = " ".join(str(e.get(k, "")) for k in ("title", "symptoms", "cause", "remedy", "tags")).lower()
            return all(t in hay for t in terms)
        items = [e for e in items if hit(e)]
    try:
        limit = max(1, min(int(limit or 200), 500))
    except (TypeError, ValueError):
        limit = 200
    return ok(entries=items[:limit], total=len(items))


def get_entry(kid: str) -> dict:
    kid = str(kid or "")
    for b in _BUILTIN:
        if _BUILTIN_PREFIX + b[0] == kid:
            return ok(**_builtin_public(b))
    for e in kb_items():
        if isinstance(e, dict) and e.get("id") == kid:
            return ok(**_public(e))
    return fail("知识库条目不存在")


def save_entry(body: dict) -> dict:
    if not isinstance(body, dict):
        return fail("参数格式不正确")
    title = str(body.get("title") or "").strip()
    if not title:
        return fail("标题不能为空")
    if len(title) > 120:
        return fail("标题过长（最多 120 字）")
    has_proto = bool(str(body.get("protocol") or "").strip())
    protocol = str(body.get("protocol") or "any").lower()
    if protocol not in PROTOCOLS:
        protocol = "any"
    full = {
        "title": title,
        "protocol": protocol,
        "symptoms": str(body.get("symptoms") or "")[:1000],
        "cause": str(body.get("cause") or "")[:1000],
        "remedy": str(body.get("remedy") or "")[:2000],
        "tags": str(body.get("tags") or "")[:200],
    }
    # 局部更新：未传的字段保留旧值（至少 title 必填）
    fields = {"title": title}
    if has_proto:
        fields["protocol"] = protocol
    for k in ("symptoms", "cause", "remedy", "tags"):
        if k in body:
            fields[k] = full[k]
    rows = kb_items()
    eid = str(body.get("id") or "").strip()
    if eid.startswith(_BUILTIN_PREFIX):
        # 内置条目不可覆盖：另存为新条目
        eid = ""
    now = int(time.time())
    if eid:
        idx = next((i for i, e in enumerate(rows) if isinstance(e, dict) and e.get("id") == eid), None)
        if idx is None:
            return fail("知识库条目不存在")
        rows[idx] = {**rows[idx], **fields, "updated_at": now}
        saved = rows[idx]
    else:
        saved = {"id": "kb-" + format(now, "x") + str(len(rows)) + str(abs(hash(title)) % 1000),
                 "protocol": "any", **fields,
                 "builtin": 0, "created_at": now, "updated_at": now}
        rows.append(saved)
    save_kb_items(rows)
    return ok(**_public(saved))


def remove_entry(kid: str) -> dict:
    kid = str(kid or "")
    if kid.startswith(_BUILTIN_PREFIX):
        return fail("内置条目不可删除")
    rows = kb_items()
    left = [e for e in rows if not (isinstance(e, dict) and e.get("id") == kid)]
    if len(left) == len(rows):
        return fail("知识库条目不存在")
    save_kb_items(left)
    return ok(removed=kid)


def match(protocol: str, text: str, limit: int = 3) -> list[dict]:
    """按协议 + 文本匹配最相关的条目，返回带 score 的公开字段。"""
    text = str(text or "").lower()
    proto = str(protocol or "").lower()
    if not text:
        return []
    scored: list[tuple[int, dict]] = []
    for b in _BUILTIN:
        ep = b[2]
        if ep != "any" and proto and ep != proto:
            continue
        score = sum(3 if len(k) >= 4 else 1 for k in _keywords_of(b) if k in text)
        if score > 0:
            scored.append((score, _builtin_public(b)))
    for e in kb_items():
        if not isinstance(e, dict):
            continue
        ep = str(e.get("protocol") or "any")
        if ep != "any" and proto and ep != proto:
            continue
        score = sum(3 if len(k) >= 4 else 1 for k in _user_keywords(e) if k in text)
        if score > 0:
            scored.append((score, _public(e)))
    scored.sort(key=lambda x: -x[0])
    out = []
    for s, e in scored[: max(1, min(int(limit or 3), 10))]:
        e = dict(e)
        e["score"] = s
        out.append(e)
    return out
