"""Start the three agents, each as its own process on its own port.

    uv run python run.py

They share one SQLite database and message each other over the Fetch.ai
network (the two public agents through their Agentverse mailboxes).
The Agentverse inspector does not support several agents on one port,
which is why this is not a Bureau.
"""

import signal
import subprocess
import sys
import time

from agents import config as C

AGENTS = [("Guest Concierge", "agents.guest_agent", C.GUEST_ADDRESS, C.GUEST_PORT),
          ("Staff Console", "agents.staff_agent", C.STAFF_ADDRESS, C.STAFF_PORT),
          ("Floor Watch", "agents.floor_watch", C.WATCH_ADDRESS, C.WATCH_PORT)]

if __name__ == "__main__":
    C.conn()  # create and seed the database before the agents start
    for name, _, addr, port in AGENTS:
        print(f"{name:16}: {addr}")
        if name != "Floor Watch":
            print(f"  connect mailbox: https://agentverse.ai/inspect/?uri=http%3A//127.0.0.1%3A{port}&address={addr}")
    procs = [subprocess.Popen([sys.executable, "-m", mod]) for _, mod, _, _ in AGENTS]

    def stop(*_):
        for p in procs:
            p.terminate()
        sys.exit(0)

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    while True:
        for (name, *_), p in zip(AGENTS, procs):
            if p.poll() is not None:
                print(f"{name} exited with code {p.returncode}; stopping the others.")
                stop()
        time.sleep(1)
