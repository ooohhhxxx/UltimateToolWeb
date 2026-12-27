import subprocess, sys, time, os
py = sys.executable
procs = []
MOCKS = os.path.dirname(os.path.abspath(__file__))
for s in ("ssh_srv.py", "modbus_srv.py", "s7_srv.py", "http_echo.py"):
    procs.append(subprocess.Popen([py, s], cwd=MOCKS))
# v1.1.25：第二个 SSH mock（端口 2223，无 SFTP 子系统、仅 exec 文件操作可用）验证命令通道兜底
env_exec = dict(os.environ, UTW_MOCK_PORT="2223", UTW_MOCK_NO_SFTP="1",
                UTW_MOCK_ROOT=os.path.join(MOCKS, "sftp_root_exec"))
procs.append(subprocess.Popen([py, "ssh_srv.py"], cwd=MOCKS, env=env_exec))
try:
    while True:
        time.sleep(2)
        if any(p.poll() is not None for p in procs):
            print("a mock exited", flush=True)
            break
finally:
    for p in procs:
        if p.poll() is None: p.terminate()
