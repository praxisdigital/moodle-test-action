"""Retry only failures reported by a completed Behat exercise."""
import json
import os
from pathlib import Path
import subprocess
import sys


def enabled(args):
    native = {"--rerun", "--auto-rerun", "--rerun-only", "--feature", "--stop-on-failure", "--dry-run"}
    return os.environ.get("BEHAT_RETRIES", "1") == "1" and not any(a.split("=")[0] in native for a in args)


def event_env(events):
    events.touch(exist_ok=False)
    params = json.loads(os.environ.get("BEHAT_PARAMS") or "{}")
    params.setdefault("extensions", {})[str(Path(__file__).with_name("events.php").resolve())] = {}
    return dict(os.environ, BEHAT_CI_EVENTS=str(events), BEHAT_PARAMS=json.dumps(params))


def results(events):
    """Distinguish a completed exercise (possibly empty) from an invalid report."""
    scenarios = {}
    last = None
    with events.open() as stream:
        for last in map(json.loads, stream):
            if last[0] == "scenario":
                key = tuple(last[1:5])  # Suite, definition, example line, step count.
                if key in scenarios:
                    return None
                scenarios[key] = last[5]
    return scenarios if last == ["end"] else None


def failures(scenarios):
    if not scenarios or any(code not in (0, 99) for code in scenarios.values()):
        return []
    return [key for key, code in scenarios.items() if code == 99]


def selector(definition, line):
    # An outline's definition selects every example. Target the actual failed row.
    return f"{definition.rsplit(':', 1)[0]}:{line}"


def prepare(count, reports):
    print(f"Retrying {count} failed Behat scenario(s) once")
    # Moodle names dumps to the second, so a quick retry can overwrite evidence.
    for path in reports.glob("**/faildump"):
        path.rename(path.with_name("first-faildump"))
        path.mkdir()
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            print("retried=true", file=out)


def recovered(count):
    print(f"::warning::{count} flaky Behat scenario(s) passed on retry")


def serial(runner, features, *args):
    command = ["php", runner, features, *args]
    if not enabled(args):
        os.execvp("php", command)

    report = Path(os.environ["GITHUB_WORKSPACE"]) / "behat-reports"
    report.mkdir(exist_ok=True)
    events = report / "serial.jsonl"
    status = subprocess.call(command, env=event_env(events))
    if status not in (0, 1):
        return status
    scenarios = results(events)
    if scenarios is None:
        print("::error::Behat did not complete cleanly; check for an aborted run or failed hooks")
        return 1
    if status == 0:
        return int(99 in scenarios.values())
    failed = failures(scenarios)
    if not failed:
        return status
    # Behat's native .rerun format preserves suites without relying on a shared cache.
    suites = {}
    for suite, definition, line, _ in failed:
        suites.setdefault(suite, []).append(selector(definition, line))
    target = report / "serial.rerun"
    target.write_text(json.dumps(suites))
    events = report / "retry.jsonl"
    prepare(len(failed), report)
    output = report / "retry-output"
    output.mkdir()
    env = dict(event_env(events), BEHAT_CI_RETRY_OUTPUT=str(output))
    status = subprocess.call(["php", runner, target, *args], env=env)
    if status:
        return status
    if results(events) != dict.fromkeys(failed, 0):
        print("::error::Behat retry did not report a pass for every failed scenario")
        return 1
    recovered(len(failed))
    return 0


if __name__ == "__main__":
    sys.exit(serial(*sys.argv[1:]))
