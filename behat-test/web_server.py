"""Job-local PHP web servers and optional caches for Moodle's revisioned ES modules."""
import collections
import json
import os
from pathlib import Path
import pwd
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request

from capacity import record

HERE = Path(__file__).resolve().parent
CONTROLLER = Path("lib/classes/route/controller/esm_controller.php")


def start_server(children, i, report, public, resources):
    (report / "faildump").mkdir(parents=True, exist_ok=True)
    port = 8000 + i
    nginx = shutil.which("nginx") if (public / CONTROLLER).is_file() else None
    origin = "127.0.0.2" if nginx else "127.0.0.1"
    cache = None
    with (report / "server.log").open("w") as log:
        server = children.start(["php", "-d", "opcache.memory_consumption=384", "-S", f"{origin}:{port}", "-t", public],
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
    return cache


def observe_servers(public, caches, children):
    for worker, cache in enumerate(caches):
        if cache:
            results = collections.Counter((cache / "results.log").read_text().splitlines())
            record("esm-cache", worker=worker, requests=sum(results.values()), hits=results["HIT"])

    # Query the long-lived web SAPI after the suite; php -i from a new CLI
    # process cannot tell us whether the worker's bytecode cache was effective.
    with tempfile.NamedTemporaryFile("w", dir=public, prefix="behat-opcache-", suffix=".php") as probe:
        probe.write('''<?php
$s = function_exists('opcache_get_status') ? opcache_get_status(false) : false;
$stats = $s['opcache_statistics'] ?? [];
$memory = $s['memory_usage'] ?? [];
echo json_encode(['enabled' => (bool)($s['opcache_enabled'] ?? false), 'full' => $s['cache_full'] ?? false,
    'used' => $memory['used_memory'] ?? 0, 'free' => $memory['free_memory'] ?? 0,
    'wasted' => $memory['wasted_memory'] ?? 0, 'oom_restarts' => $stats['oom_restarts'] ?? 0,
    'hash_restarts' => $stats['hash_restarts'] ?? 0, 'manual_restarts' => $stats['manual_restarts'] ?? 0,
    'hits' => $stats['hits'] ?? 0, 'misses' => $stats['misses'] ?? 0]);
''')
        probe.flush()
        for worker in range(len(caches)):
            if children.signal or (children.deadline and time.monotonic() >= children.deadline):
                break
            host = "127.0.0.2" if caches[worker] else "127.0.0.1"
            url = f"http://{host}:{8000 + worker}/{Path(probe.name).name}"
            try:
                client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with client.open(url, timeout=1) as response:
                    record("web-opcache", worker=worker, **json.load(response))
            except (OSError, ValueError):
                print(f"No web OPcache readings for worker {worker}")
