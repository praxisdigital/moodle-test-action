"""Run independent batches inside one Linux Actions job, using the site's own Behat."""
import collections
import contextlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time

import retry
from web_server import start_server

HERE = Path(__file__).resolve().parent
MARKS = {0: ".", 10: "-", 20: "P", 30: "U", 99: "F"}
STATES = {0: "passed", 99: "failed", 20: "pending", 30: "undefined", 10: "skipped"}


class Interrupted(Exception):
    def __init__(self, status):
        self.status = status


class Children:
    """Keep process groups, including Behat's optional PHP/Xdebug relaunch."""
    def __init__(self):
        self.active = set()
        self.servers = {}
        self.signal = None
        self.deadline = None

    def interrupt(self, signum, frame):
        self.signal = signum

    def check(self):
        if self.signal:
            raise Interrupted(128 + self.signal)
        if self.deadline and time.monotonic() >= self.deadline:
            raise Interrupted(124)
        for server, (worker, service) in self.servers.items():
            status = server.poll()
            if status is not None:
                reason = signal.Signals(-status).name if status < 0 else f"exit status {status}"
                raise RuntimeError(f"Worker {worker} {service} (PID {server.pid}) exited: {reason}; "
                                   f"see {worker_key(worker)}/server.log")

    def start(self, args, **kwargs):
        self.check()
        child = subprocess.Popen(args, start_new_session=True, **kwargs)
        self.active.add(child)
        return child

    def wait(self, child):
        while child.poll() is None:
            self.check()
            time.sleep(0.05)
        self.check()
        if child.returncode:
            raise RuntimeError(f"{child.args[0]} exited with status {child.returncode}")
        self.retire(child)

    def retire(self, child):
        # A dead launcher is not proof its test process has exited. Do not
        # give this worker's database to another batch while a child owns it.
        try:
            os.killpg(child.pid, 0)
        except ProcessLookupError:
            self.active.remove(child)
            return
        raise RuntimeError(f"{child.args[0]} exited with descendants still running")

    def run(self, args, **kwargs):
        self.wait(self.start(args, **kwargs))

    def close(self):
        for sig in (signal.SIGINT, signal.SIGKILL):
            for child in self.active:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(child.pid, sig)
            deadline = time.monotonic() + 2
            while self.active and time.monotonic() < deadline:
                for child in list(self.active):
                    child.poll()  # Reap the leader; descendants can outlive it.
                    try:
                        os.killpg(child.pid, 0)
                    except ProcessLookupError:
                        self.active.remove(child)
                if self.active:
                    time.sleep(0.05)
        for child in self.active:
            child.wait()


def partition(events, workers):
    """Keep outline rows together. Partition independently per suite because
    each Behat process has one suite/config and one list of original selectors."""
    suites = {}
    seen = set()
    for kind, suite, selector, line, steps, result, javascript in events:
        identity = (suite, selector, line)
        if kind != "scenario" or identity in seen:
            raise RuntimeError(f"Invalid or duplicate discovery result: {identity}")
        seen.add(identity)
        suites.setdefault(suite, {}).setdefault(selector, []).append((line, steps, javascript))
    queue = []
    for suite, selectors in suites.items():
        batches = [([], collections.Counter()) for _ in range(min(workers, len(selectors)))]
        loads = [0] * len(batches)
        # Assign browser work first, largest outlines first within each group.
        # Use a fixed cost estimate, then fill the gaps with lighter selectors.
        weights = {s: sum(max(1, n) * (4 if js else 1) for _, n, js in rows) for s, rows in selectors.items()}

        def priority(selector):
            return any(js for _, _, js in selectors[selector]), weights[selector]

        for selector in sorted(selectors, key=priority, reverse=True):
            slot = loads.index(min(loads))
            paths, expected = batches[slot]
            paths.append(selector)
            expected.update((suite, selector, line) for line, _, _ in selectors[selector])
            loads[slot] += weights[selector]
        queue.extend((suite, paths, expected) for paths, expected in batches)
    return collections.deque(queue)


def worker_key(i):
    return f"ci_behat_{i:04d}"


def clone_files(children, workspace, i):
    seed = workspace / worker_key(0)
    dest = workspace / worker_key(i)
    dest.mkdir()
    children.run(["cp", "-a", "--reflink=auto", "-T", seed, dest])
    data = dest / "behatrun"
    for name in ("cache", "localcache", "temp", "trashdir"):
        if (data / name).is_dir():
            shutil.rmtree(data / name)
    # Leave content-addressed filedir payloads untouched. Relocate the reset
    # fixtures, compiled theme CSS and Moodle config/manifest files. Fixed-width
    # worker names and ports keep PHP serialized string lengths valid.
    for root, dirs, files in os.walk(dest):
        if Path(root) == data and "filedir" in dirs:
            dirs.remove("filedir")
        for name in files:
            children.check()
            path = Path(root) / name
            if path.is_symlink():
                continue
            original = path.read_bytes()
            content = original.replace(b"ci_behat_0000", worker_key(i).encode()).replace(
                b"127.0.0.1:8000", f"127.0.0.1:{8000+i}".encode())
            if content != original:
                path.write_bytes(content)


def behat_args():
    # The coordinator owns paths, formatter, and run.php orchestration options.
    # Do not silently reinterpret these or allow a second set of selectors.
    args = iter(shlex.split(os.environ.get("ADDITIONAL_BEHAT_ARGUMENTS", "")))
    result = []
    for arg in args:
        key, equals, value = arg.partition("=")
        if key in ("--tags", "-t", "--name", "-n", "--suite", "--profile", "-p", "--role", "--narrative"):
            value = value if equals else next(args, "")
            if not value:
                raise ValueError(f"{key} requires a value")
            key = {"-t": "--tags", "-n": "--name", "-p": "--profile"}.get(key, key)
            result.append(f"{key}={value}")
        elif arg in ("--dry-run", "--strict", "--stop-on-failure", "--verbose", "--allow-no-tests"):
            result.append(arg)
        else:
            raise ValueError(f"{arg} is unsupported with multiple workers; use behat_workers: '1' for native run.php options")
    return result


def launch(children, workspace, moodle, report, i, args, target, discover=False):
    events = report / (target.name + ".jsonl")
    log = report / (target.name + ".log")
    env = dict(retry.event_env(events), BEHAT_CI_WORKER=str(i), BEHAT_CI_DISCOVER="1" if discover else "")
    config = workspace / worker_key(i) / "behatrun/behat/behat.yml"
    with log.open("w") as output:
        child = children.start(["php", moodle / "vendor/bin/behat", "--config", config, "--format=progress",
                                "--no-colors", *args, target], env=env, cwd=moodle, stdout=output, stderr=subprocess.STDOUT)
    return child, events, log


class Progress:
    def __init__(self, total):
        self.total = total
        self.steps = collections.Counter()
        self.scenarios = collections.Counter()
        self.done = self.row = 0
        self.last = time.monotonic()

    def end_line(self):
        if self.row:
            print(f"  {self.done}/{self.total} ({100*self.done//max(1, self.total)}%)")
            self.row = 0
        self.last = time.monotonic()

    def step(self, code):
        self.steps[code] += 1
        self.done += 1
        self.row += 1
        print(MARKS[code], end="", flush=True)
        if self.row == 70:
            self.end_line()

    def summary(self):
        self.end_line()
        for unit, counts in (("scenarios", self.scenarios), ("steps", self.steps)):
            parts = [f"{counts[k]} {v}" for k, v in STATES.items() if counts[k]]
            print(f"{sum(counts.values())} {unit} ({', '.join(parts)})")


def diagnostics(log):
    # Keep the original native report in the artifact. The console already has
    # global dots, counts and timing, so print only the worker's diagnostics.
    native_progress = re.compile(
        r"^[.FUP\-]+(?:\s+\d+(?:/\d+.*)?)?$|^\d+ (?:scenarios?|steps?)(?: \(.*\))?$|"
        r"^\d+m[\d.]+s \(.*\)$")
    return "\n".join(line for line in log.read_text(errors="replace").splitlines()
                     if not native_progress.fullmatch(line)).strip()


def run_batches(children, workspace, moodle, reports, args, queue, workers, total, retrying=False):
    started = time.monotonic()
    progress = Progress(total)
    batch_scenarios = collections.Counter()
    active = {}
    failed = []
    number = 0
    with contextlib.ExitStack() as streams:
        while queue or active:
            children.check()
            for i in range(workers):
                if i in active:
                    proc, reader, expected, ended, log = active[i]
                    status = proc.poll()
                    for line in reader:
                        event = json.loads(line)
                        if event[0] == "step":
                            progress.step(event[1])
                        elif event[0] == "scenario":
                            expected.subtract([tuple(event[1:4])])
                            progress.scenarios[event[5]] += 1
                            batch_scenarios[i] += 1
                        elif event[0] == "end":
                            ended = True
                    active[i] = proc, reader, expected, ended, log
                    if status is None:
                        continue
                    reader.close()
                    del active[i]
                    progress.end_line()
                    print(f"[worker {i}] Finished after {time.monotonic() - started:.2f}s; "
                          f"scenarios reported: {batch_scenarios.pop(i, 0)}")
                    if status or not ended or any(expected.values()):
                        failed.append((i, status, ended, expected, log))
                    children.retire(proc)
                if queue:
                    suite, paths, expected = queue.popleft()
                    number += 1
                    report = reports / worker_key(i)
                    prefix = "retry" if retrying else "batch"
                    target = report / f"{prefix}-{number}.scenarios"
                    target.write_text("\n".join(paths) + "\n")
                    flags = [a for a in args if not a.startswith("--suite=")]
                    progress.end_line()
                    print(f"[worker {i}, suite {suite}] Starting batch; scenario definitions: {len(paths)}")
                    proc, events, log = launch(children, workspace, moodle, report, i, flags + [f"--suite={suite}"], target)
                    active[i] = proc, streams.enter_context(events.open()), expected, False, log
            if time.monotonic() - progress.last >= 10:
                progress.end_line()
            time.sleep(0.05)
    progress.end_line()
    for i, status, ended, expected, log in failed:
        complete = ended and not any(expected.values())
        print(f"[worker {i}, exit {status}] {log.name}" + ("" if complete else " — incomplete scenario report"))
        for (suite, selector, line), count in expected.items():
            if count:
                reason = "Missing" if count > 0 else "Unexpected or duplicate"
                print(f"{reason} scenario: {suite} {selector.rsplit(':', 1)[0]}:{line}")
        print(diagnostics(log))
    progress.summary()
    if progress.done != total:
        print(f"Expected {total} steps from discovery, received {progress.done}")
        return 1
    if not failed:
        if retrying and progress.scenarios[0] != sum(progress.scenarios.values()):
            print("::error::Behat retry did not report a pass for every failed scenario")
            return 1
        return 0
    if retrying or not retry.enabled(args):
        return 1

    # The initial queue is drained. Reuse its workers and deadline for one pass
    # over failed rows, only if every failing batch reported cleanly.
    retry_steps = 0
    for _, status, ended, expected, log in failed:
        if status != 1 or not ended or any(expected.values()):
            return 1
        failures = retry.failures(retry.results(log.with_suffix(".jsonl")))
        if not failures:
            return 1
        paths = [retry.selector(definition, line) for _, definition, line, _ in failures]
        queue.append((failures[0][0], paths, collections.Counter(key[:3] for key in failures)))
        retry_steps += sum(key[3] for key in failures)
    retry.prepare(progress.scenarios[99], reports)
    status = run_batches(children, workspace, moodle, reports, args, queue, workers, retry_steps, retrying=True)
    if not status:
        if progress.scenarios[0] + progress.scenarios[99] == sum(progress.scenarios.values()):
            print(f"{sum(progress.scenarios.values())} scenarios passed overall")
        retry.recovered(progress.scenarios[99])
    return status


def run(children, feature_dir, resources):
    workspace = Path(os.environ["GITHUB_WORKSPACE"])
    moodle = Path(os.environ["MOODLE_DIR"])
    public = Path(os.environ["MOODLE_PUBLIC_DIR"])
    workers = int(os.environ["BEHAT_WORKERS"])
    minutes = int(os.environ["BEHAT_STEP_TIMEOUT_MINUTES"])
    children.deadline = time.monotonic() + minutes * 60
    args = behat_args()
    reports = workspace / "behat-reports"
    seed_report = reports / worker_key(0)
    start_server(children, 0, seed_report, public, resources)
    print("Initializing one clean Behat site")
    children.run(["php", public / "admin/tool/behat/cli/init.php"], cwd=moodle)
    # Use Behat itself to resolve the current profile, suite, name/tag filters,
    # backgrounds and outline examples, without executing step definitions.
    discovery_args = [a for a in args if a not in ("--strict", "--stop-on-failure", "--dry-run")]
    proc, events, log = launch(children, workspace, moodle, seed_report, 0, discovery_args + ["--dry-run"],
                               feature_dir, discover=True)
    try:
        children.wait(proc)
    except RuntimeError:
        print(log.read_text(errors="replace"))
        raise
    records = [json.loads(line) for line in events.read_text().splitlines()]
    if not records or records.pop() != ["end"]:
        raise RuntimeError(f"Incomplete Behat discovery; see {log}")
    queue = partition(records, workers)
    workers = min(workers, len(queue))
    total = sum(row[4] for row in records)
    print(f"Selected {len(records)} scenarios, {total} steps; using {workers} workers")
    if not workers:
        if "--allow-no-tests" not in args:
            raise RuntimeError("No matching Behat scenarios were discovered")
        return 0
    database = ["bash", HERE / "database.sh"]
    if workers > 1:
        print(f"Cloning the clean database and dataroot for {workers-1} additional workers")
        children.run([*database, "snapshot"])
    # Bound simultaneous database imports independently of the test process count.
    for first in range(1, workers, 4):
        imports = []
        for i in range(first, min(first + 4, workers)):
            imports.append(children.start([*database, "restore", str(i)], stdout=subprocess.DEVNULL))
            clone_files(children, workspace, i)
        for proc in imports:
            children.wait(proc)
    for i in range(1, workers):
        start_server(children, i, reports / worker_key(i), public, resources)
    return run_batches(children, workspace, moodle, reports, args, queue, workers, total)


def main():
    children = Children()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, children.interrupt)
    started = time.monotonic()
    with contextlib.ExitStack() as resources:
        try:
            status = run(children, Path(sys.argv[1]).resolve(), resources)
        except Interrupted as stop:
            status = stop.status
            print("\nBehat runner timed out" if status == 124 else "\nBehat run cancelled")
        except (OSError, ValueError, RuntimeError) as error:
            print(f"Behat run failed: {error}", file=sys.stderr)
            status = 1
        finally:
            children.close()
    if children.signal:
        status = 128 + children.signal
    print(f"Behat wall time including worker setup and cleanup: {time.monotonic()-started:.2f}s")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            print(f"status={status}", file=out)
    return status


if __name__ == "__main__":
    sys.exit(main())
