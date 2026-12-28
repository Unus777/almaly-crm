"""Check navigation and controls against an isolated local CRM with disposable demo accounts."""

import os
import socket
import subprocess
import threading
import time

import uvicorn

from scripts import company
from scripts.company_seed import seed
from scripts.local import ROOT, temporary_cluster


def main():
    for key in list(os.environ):
        if key.startswith(("PG", "CRM_", "VAPID")):
            del os.environ[key]
    with temporary_cluster() as cluster, socket.socket() as sock:
        company.TRAINING = cluster.home
        os.environ["CRM_DATABASE_URL"] = company.training_dsn()
        cluster.migrate()
        seed()
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}/"
        server = uvicorn.Server(
            uvicorn.Config(company.create_app(training=True), log_level="warning")
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            else:
                raise RuntimeError("Учебный сервер не запустился")
            subprocess.run(
                ["node", ROOT / "tests/company_controls.cjs", origin],
                check=True,
                timeout=240,
            )
            subprocess.run(
                ["node", ROOT / "tests/company_map.cjs", origin],
                check=True,
                timeout=60,
            )
        finally:
            server.should_exit = True
            thread.join(10)


if __name__ == "__main__":
    main()
