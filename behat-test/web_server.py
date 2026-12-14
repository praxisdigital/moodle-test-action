"""Job-local PHP web servers and optional caches for Moodle's revisioned ES modules."""
import os
from pathlib import Path
import pwd
import shutil
import socket
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
CONTROLLER = Path("lib/classes/route/controller/esm_controller.php")


def start_server(children, i, report, public, resources):
    (report / "faildump").mkdir(parents=True, exist_ok=True)
    port = 8000 + i
    nginx = shutil.which("nginx") if (public / CONTROLLER).is_file() else None
    origin = "127.0.0.2" if nginx else "127.0.0.1"
    with (report / "server.log").open("w") as log:
        server = children.start(["php", "-d", "opcache.enable=1", "-d", "opcache.memory_consumption=384",
                                 "-S", f"{origin}:{port}", "-t", public],
                                env=dict(os.environ, BEHAT_CI_WORKER=str(i)), stdout=log, stderr=subprocess.STDOUT)
        children.servers[server] = (i, "PHP")
        if nginx:
            cache = Path(resources.enter_context(tempfile.TemporaryDirectory(prefix="behat-esm-", dir="/tmp")))
            config = (HERE / "esm-cache.conf").read_text().replace("WORKER_PORT", str(port))
            (cache / "nginx.conf").write_text(config)
            identity = {}
            if os.geteuid() == 0:
                # nginx needs only its private cache and an unprivileged port.
                nobody = pwd.getpwnam("nobody")
                os.chown(cache, nobody.pw_uid, nobody.pw_gid)
                os.chown(cache / "nginx.conf", nobody.pw_uid, nobody.pw_gid)
                identity = dict(user=nobody.pw_uid, group=nobody.pw_gid, extra_groups=[])
            proxy = children.start([nginx, "-p", str(cache), "-c", "nginx.conf", "-e", "stderr"],
                                   stdout=log, stderr=subprocess.STDOUT, **identity)
            children.servers[proxy] = (i, "nginx")

    deadline = time.monotonic() + 30
    for host in dict.fromkeys((origin, "127.0.0.1")):
        while time.monotonic() < deadline:
            children.check()
            try:
                with socket.create_connection((host, port), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError(f"Web server for worker {i} did not start")
