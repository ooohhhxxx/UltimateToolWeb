# -*- coding: utf-8 -*-
"""本地 Modbus TCP 从站，用于测试 Modbus 页面"""
from pymodbus.datastore import ModbusDeviceContext, ModbusSequentialDataBlock, ModbusServerContext
from pymodbus.server import StartTcpServer

if __name__ == "__main__":
    hr = ModbusSequentialDataBlock(1, [11, 22, 33, 44, 55, 66, 77, 88] + [0] * 120)
    co = ModbusSequentialDataBlock(1, [0, 1, 0, 1, 0, 0, 0, 0] + [0] * 120)
    ir = ModbusSequentialDataBlock(1, [7, 8, 9, 10] + [0] * 120)
    di = ModbusSequentialDataBlock(1, [1, 0, 1, 0] + [0] * 120)
    dev = ModbusDeviceContext(hr=hr, co=co, ir=ir, di=di)
    ctx = ModbusServerContext(devices={1: dev}, single=False)
    print("modbus tcp server on 127.0.0.1:1502", flush=True)
    StartTcpServer(context=ctx, address=("127.0.0.1", 1502))
