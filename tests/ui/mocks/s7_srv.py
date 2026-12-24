# -*- coding: utf-8 -*-
"""本地 S7 服务端（python-snap7），用于测试 S7 PLC 页面"""
import time

from snap7.server import Server
from snap7.type import SrvArea

if __name__ == "__main__":
    srv = Server()
    srv.create()
    db1 = bytearray(1024)
    db1[0:2] = (1234).to_bytes(2, "big")   # DB1.DBW0
    db1[2] = 7                             # DB1.DBB2
    srv.register_area(SrvArea.DB, 1, db1)
    for area in (SrvArea.PE, SrvArea.PA, SrvArea.MK):
        srv.register_area(area, 0, bytearray(1024))
    srv.start(tcp_port=1102)
    print("s7 server on 127.0.0.1:1102", flush=True)
    while True:
        time.sleep(1)
