import subprocess, sys, time, os
py = sys.executable
procs = []
for s in ("ssh_srv.py", "modbus_srv.py", "s7_srv.py", "http_echo.py"):
    procs.append(subprocess.Popen([py, s], cwd=os.path.dirname(os.path.abspath(__file__))))
try:
    while True:
        time.sleep(2)
        if any(p.poll() is not None for p in procs):
            print("a mock exited", flush=True)
            break
finally:
    for p in procs:
        if p.poll() is None: p.terminate()
