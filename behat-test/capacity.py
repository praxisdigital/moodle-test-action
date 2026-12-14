"""Low-frequency observations for a single Linux Behat job (stdlib only)."""
import collections
import csv
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import time
import urllib.request


def record(event, **details):
    root = os.environ.get("BEHAT_OBSERVATIONS")
    if root:
        try:
            with (Path(root) / "metrics/events.jsonl").open("a") as out:
                print(json.dumps(dict(event=event, time=time.monotonic(), **details)), file=out)
        except OSError as error:
            print(f"Could not record Behat timing: {error}", file=sys.stderr)


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=5,
                                   stderr=subprocess.DEVNULL).strip()


def cgroup(cid):
    """Resolve the container's cgroup once; sampling needs no Docker stats process."""
    if cid:
        pid = docker("inspect", "-f", "{{.State.Pid}}", cid)
        for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines():
            if line.startswith("0::"):
                return Path("/sys/fs/cgroup") / line[3:].lstrip("/")
    return None


def container_cgroups(root):
    files = {}
    for service in ("selenium", "db"):
        try:
            if service == "selenium" or os.environ["BEHAT_WORKERS"] != "1":
                cid = (root / f"{service}.cid").read_text().strip()
            else:
                port = "5432" if os.environ["DBTYPE"] == "pgsql" else "3306"
                cid = docker("ps", "-q", "--filter", f"publish={port}")
            files[service] = cgroup(cid)
        except (OSError, subprocess.SubprocessError) as error:
            print(f"No {service} cgroup readings: {error}", file=sys.stderr)
    return files


def cpu_ticks():
    # guest and guest_nice are already accounted for in user and nice.
    ticks = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return sum(ticks), sum(ticks) - ticks[3] - ticks[4], ticks[4]


def service_ticks(groups):
    """Cumulative CPU ticks. Keep PHP processes separate across exits and PID reuse."""
    counters = {}
    for service, group in groups.items():
        if group:
            try:
                stats = dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())
                counters[service] = {group: int(stats["usage_usec"]) * os.sysconf("SC_CLK_TCK") / 1e6}
            except (OSError, KeyError, ValueError):
                pass
    php = {}
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = path.read_text().split()
            if re.fullmatch(r"\(php(?:\d+\.\d+)?\)", fields[1]):
                # /proc/pid/stat: pid, starttime, utime and stime.
                php[fields[0], fields[21]] = int(fields[13]) + int(fields[14])
        except (OSError, ValueError, IndexError):
            continue
    if php:
        counters["php"] = php
    return counters


def cpu_shares(previous, current, total):
    """Percentage of the whole runner, using the same denominator as CPU busy."""
    shares = {}
    for service, values in current.items():
        old = previous.get(service, {})
        common = old.keys() & values.keys()
        if common and total > 0:
            used = sum(values[k] - old[k] for k in common)
            shares[f"{service}_cpu_pct"] = round(100 * used / total, 2)
    return shares


def sample(root):
    groups = container_cgroups(root)
    previous = cpu_ticks()
    previous_services = {}
    with (root / "metrics/samples.csv").open("w") as out:
        fields = ("time", "cpu_busy_pct", "iowait_pct", "ram_total_mib", "ram_available_mib",
                  "swap_used_mib", "memory_psi_some_avg10_pct", "cpu_psi_some_avg10_pct",
                  "selenium_mib", "db_mib", "active_sessions", "php_cpu_pct", "selenium_cpu_pct", "db_cpu_pct")
        writer = csv.DictWriter(out, fields)
        writer.writeheader()
        while not (root / "stopping").exists():
            ticks = cpu_ticks()
            total, busy, wait = (a - b for a, b in zip(ticks, previous))
            previous = ticks
            mem = {parts[0]: int(parts[1]) / 1024 for parts in
                   (line.split() for line in Path("/proc/meminfo").read_text().splitlines())}
            row = dict(time=time.monotonic(), ram_total_mib=mem["MemTotal:"],
                       ram_available_mib=mem["MemAvailable:"], swap_used_mib=mem["SwapTotal:"] - mem["SwapFree:"])
            if total:
                row.update(cpu_busy_pct=round(100 * busy / total, 2), iowait_pct=round(100 * wait / total, 2))
            services = service_ticks(groups)
            row.update(cpu_shares(previous_services, services, total))
            previous_services = services
            for resource in ("cpu", "memory"):
                try:
                    pressure = Path(f"/proc/pressure/{resource}").read_text().splitlines()[0]
                    row[f"{resource}_psi_some_avg10_pct"] = pressure.split("avg10=")[1].split()[0]
                except OSError:
                    pass
            try:
                with urllib.request.urlopen("http://127.0.0.1:4444/status", timeout=1) as response:
                    nodes = json.load(response)["value"]["nodes"]
                row["active_sessions"] = sum(slot.get("session") is not None
                                             for node in nodes for slot in node["slots"])
            except (OSError, ValueError, KeyError, TypeError):
                pass
            for service, path in groups.items():
                if path:
                    try:
                        row[f"{service}_mib"] = round(int((path / "memory.current").read_text()) / 2**20, 1)
                    except OSError:
                        pass
            writer.writerow(row)
            out.flush()
            time.sleep(5)


def summary(root):
    metrics = root / "metrics"
    events = [json.loads(line) for line in (metrics / "events.jsonl").read_text().splitlines()]
    times = {e["event"]: e["time"] for e in events}
    if "execute-end" in times:
        times["end"] = times["execute-end"]  # Exclude post-suite probes.
    print(f"### Behat capacity · {os.environ['BEHAT_WORKERS']} requested worker(s)")
    if "BEHAT_TARGET" in os.environ:
        print(f"\n{os.environ['BEHAT_TARGET']}")
    if "execute" in times and "GITHUB_WORKSPACE" in os.environ:
        workspace = Path(os.environ["GITHUB_WORKSPACE"])
        for label, checkout in (("Plugin", workspace / "plugin-src"), ("Moodle", workspace / "moodle"),
                                ("Action", Path(__file__).parent)):
            revision = subprocess.run(["git", "-C", checkout, "rev-parse", "HEAD"], capture_output=True, text=True)
            if revision.returncode == 0:
                print(f"\n{label}: `{revision.stdout.strip()}`")
    print(f"\nRunner: {len(os.sched_getaffinity(0))} logical CPUs available to the job.\n")
    for event in events:
        if event["event"] == "clone":
            print(f"Discovery selected {event['scenarios']} scenario(s) for {event['workers']} worker(s).\n")
    print("| Phase | Elapsed |\n|---|---:|")
    for label, start, end in [
        ("Selenium launch to ready (overlaps setup)", "selenium-start", "selenium-ready"),
        ("Time blocked waiting for Selenium", "selenium-wait", "selenium-available"),
        ("Database launch to ready (overlaps setup)", "db-start", "db-ready"),
        ("Time blocked waiting for database", "db-wait", "db-available"),
        ("Moodle init", "init", "init-end"), ("Discovery", "init-end", "clone"),
        ("Clone and start additional workers", "clone", "execute"), ("Run scenarios", "execute", "end"),
    ]:
        if start in times and end in times:
            print(f"| {label} | {times[end] - times[start]:.1f}s |")

    workers = collections.Counter()
    finishes = {}
    for event in events:
        if event["event"] == "batch-done":
            workers[event["worker"]] += event["scenarios"]
            finishes[event["worker"]] = event["time"]
    if workers:
        print("\n| Worker | Scenarios reported | Last batch finished after execution start |\n|---:|---:|---:|")
        for worker in sorted(workers):
            elapsed = finishes[worker] - times["execute"]
            print(f"| {worker} | {workers[worker]} | {elapsed:.1f}s |")

    caches = [e for e in events if e["event"] == "esm-cache"]
    if caches:
        requests = sum(e["requests"] for e in caches)
        hits = sum(e["hits"] for e in caches)
        print(f"\nVersioned JavaScript module requests: {requests}; "
              f"served from worker caches: {hits}; forwarded to PHP: {requests - hits}.")
    for event in events:
        if event["event"] == "server-exit":
            print(f"\nWorker {event['worker']} {event['service']} (PID {event['pid']}) "
                  f"exited unexpectedly: {event['reason']}. See its server.log.")
        if event["event"] == "web-opcache":
            state = "enabled" if event["enabled"] else "disabled or unavailable"
            print(f"\nWorker {event['worker']} PHP web OPcache: {state}; "
                  f"{event['hits']} hits, {event['misses']} misses"
                  + (" (cache full)." if event["full"] else "."))
            if event["enabled"]:
                print(f"Memory: {event['used']/2**20:.1f} MiB used, {event['free']/2**20:.1f} MiB free, "
                      f"{event['wasted']/2**20:.1f} MiB wasted. Restarts: {event['oom_restarts']} out of memory, "
                      f"{event['hash_restarts']} hash full, {event['manual_restarts']} manual.")

    samples = metrics / "samples.csv"
    rows = []
    if samples.exists() and "execute" in times:
        with samples.open() as source:
            rows = [r for r in csv.DictReader(source)
                    if times["execute"] <= float(r["time"]) <= times.get("end", float("inf"))]
    print(f"\nResource samples during scenario execution: {len(rows)} (5s interval).")
    if not rows:
        return
    print("\n| Execution resource | Observed value |\n|---|---:|")
    for label, field, reduce, unit in [
        ("CPU busy, mean", "cpu_busy_pct", statistics.mean, "%"),
        ("CPU busy, peak", "cpu_busy_pct", max, "%"),
        ("CPU share: PHP CLI and web, mean", "php_cpu_pct", statistics.mean, "%"),
        ("CPU share: Selenium and browsers, mean", "selenium_cpu_pct", statistics.mean, "%"),
        ("CPU share: database, mean", "db_cpu_pct", statistics.mean, "%"),
        ("CPU I/O wait, mean", "iowait_pct", statistics.mean, "%"),
        ("Peak CPU stall time (10s avg)", "cpu_psi_some_avg10_pct", max, "%"),
        ("Total runner RAM", "ram_total_mib", max, " MiB"),
        ("Least available runner RAM", "ram_available_mib", min, " MiB"),
        ("Peak swap used", "swap_used_mib", max, " MiB"),
        ("Peak memory stall time (10s avg)", "memory_psi_some_avg10_pct", max, "%"),
        ("Peak Selenium container memory", "selenium_mib", max, " MiB"),
        ("Peak database container memory", "db_mib", max, " MiB"),
        ("Peak simultaneous browser sessions", "active_sessions", max, ""),
    ]:
        values = [float(r[field]) for r in rows if r[field]]
        result = f"{reduce(values):.1f}{unit}" if values else "unavailable"
        print(f"| {label} | {result} |")


if __name__ == "__main__":
    root = Path(os.environ["BEHAT_OBSERVATIONS"])
    if sys.argv[1] == "mark":
        record(sys.argv[2])
    elif sys.argv[1] == "serial-end":
        with (root / "serial.log").open(errors="replace") as log:
            for line in log:
                match = re.match(r"^(\d+) scenarios?\b", re.sub(r"\x1b\[[\d;]*m", "", line))
                if match:
                    record("batch-done", worker=0, scenarios=int(match[1]))
        record("end")
    elif sys.argv[1] == "sample":
        sample(root)
    elif sys.argv[1] == "summary":
        summary(root)
