import collections
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import parallel
import retry


class ParallelBehatTest(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("BEHAT_TEST_PROJECT"), "requires Composer Behat installation")
    def test_native_discovery_execution_and_worker_failure(self):
        project = Path(os.environ["BEHAT_TEST_PROJECT"]).resolve()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            features = root / "features"
            features.mkdir()
            (features / "sample.feature").write_text("""Feature: Worker reporting
  Background:
    Given a passing step
  @selected @javascript
  Scenario Outline: An example
    Given a passing step
    Examples:
      | case |
      | one  |
      | two  |
  @selected
  Scenario: A failure
    When the step fails
    Then a passing step
  Scenario: Not selected
    Given a passing step
""")
            (features / "FeatureContext.php").write_text("""<?php
class FeatureContext implements Behat\\Behat\\Context\\Context {
    /** @Given a passing step */
    public function passing() {}
    /** @When the step fails */
    public function failing() { throw new RuntimeException('Deliberate fixture failure'); }
}
""")
            reports = root / "reports"
            for worker in range(2):
                key = parallel.worker_key(worker)
                config = root / key / "behatrun/behat"
                config.mkdir(parents=True)
                # JSON is a YAML subset, so no additional Python dependencies.
                (config / "behat.yml").write_text(json.dumps({"default": {"autoload": {"": str(features)},
                    "suites": {"default": {"paths": [str(features)], "contexts": ["FeatureContext"]}}}}))
                (reports / key).mkdir(parents=True)
            children = parallel.Children()
            self.addCleanup(children.close)
            args = ["--tags=@selected,@other"]
            proc, events, log = parallel.launch(children, root, project, reports / parallel.worker_key(0),
                                               0, args + ["--dry-run"], features, discover=True)
            proc.wait(timeout=30)
            self.assertEqual(proc.returncode, 0, log.read_text())
            children.retire(proc)
            records = [json.loads(line) for line in events.read_text().splitlines()]
            self.assertEqual(records.pop(), ["end"])
            self.assertEqual(len(records), 3)
            self.assertEqual(sum(row[4] for row in records), 7)
            self.assertEqual([row[6] for row in records], [True, True, False])
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = parallel.run_batches(children, root, project, reports, args,
                                              parallel.partition(records, 2), 2, 7)
            timings = [json.loads(line) for path in reports.glob("*/batch-*.jsonl")
                       for line in path.read_text().splitlines() if line.startswith('["scenario",')]
            self.assertEqual(sorted(t[5] for t in timings), [0, 0, 99])
            self.assertEqual(sum(t[6] for t in timings), 2)
            self.assertEqual(len({t[3] for t in timings}), 3)
            self.assertTrue(all(t[7] >= 0 for t in timings))
            self.assertEqual(status, 1)
            self.assertIn("3 scenarios (2 passed, 1 failed)", output.getvalue())
            self.assertIn("7 steps (5 passed, 1 failed, 1 skipped)", output.getvalue())
            self.assertIn("Deliberate fixture failure", output.getvalue())
            self.assertIn("sample.feature:12", output.getvalue())
            self.assertNotIn("incomplete scenario report", output.getvalue())
            self.assertEqual(len(list(reports.glob("*/retry-*.scenarios"))), 1)
            self.assertNotIn("::warning::", output.getvalue())

    @unittest.skipUnless(os.environ.get("BEHAT_TEST_PROJECT"), "requires Composer Behat installation")
    def test_only_the_failed_outline_example_runs_again(self):
        project = Path(os.environ["BEHAT_TEST_PROJECT"]).resolve()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / parallel.worker_key(0) / "behatrun/behat/behat.yml"
            config.parent.mkdir(parents=True)
            feature = root / "flaky.feature"
            feature.write_text("""Feature: Retry
  Scenario Outline: Occasional failure
    Given case <id>
    Examples:
      | id |
      | 1  |
      | 2  |
""")
            (root / "FeatureContext.php").write_text("""<?php
class FeatureContext implements Behat\\Behat\\Context\\Context {
    /** @Given case :id */
    public function runCase($id) {
        $file = __DIR__ . '/attempts';
        file_put_contents($file, $id, FILE_APPEND);
        if (file_get_contents($file) === '12') { throw new RuntimeException('Transient failure'); }
    }
}
""")
            config.write_text(json.dumps({"default": {"autoload": {"": temp},
                "suites": {"default": {"paths": [str(feature)], "contexts": ["FeatureContext"]}}}}))
            records = [["scenario", "default", f"{feature}:2", line, 1, 0, False] for line in (6, 7)]
            children = parallel.Children()
            self.addCleanup(children.close)
            for mode in ("parallel", "serial", "disabled"):
                reports = root / mode
                (reports / parallel.worker_key(0)).mkdir(parents=True)
                output = io.StringIO()
                enabled = mode != "disabled"
                with self.subTest(mode=mode), contextlib.redirect_stdout(output), patch.dict(
                        os.environ, GITHUB_WORKSPACE=str(reports), BEHAT_RETRIES=str(int(enabled))):
                    (root / "attempts").write_text("")
                    if mode == "serial":
                        status = retry.serial(project / "vendor/bin/behat", feature, f"--config={config}")
                    else:
                        status = parallel.run_batches(children, root, project, reports, [],
                                                      parallel.partition(records, 1), 1, 2)
                    self.assertEqual(status, 0 if enabled else 1, output.getvalue())
                    self.assertEqual((root / "attempts").read_text(), "122" if enabled else "12")
                    self.assertEqual("::warning::" in output.getvalue(), enabled)

    @unittest.skipUnless(os.environ.get("BEHAT_TEST_PROJECT"), "requires Composer Behat installation")
    def test_stop_on_failure_stops_one_batch_but_runs_the_next_suite(self):
        project = Path(os.environ["BEHAT_TEST_PROJECT"]).resolve()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report = root / "reports" / parallel.worker_key(0)
            report.mkdir(parents=True)
            config = root / parallel.worker_key(0) / "behatrun/behat"
            config.mkdir(parents=True)
            (root / "FeatureContext.php").write_text("""<?php
class FeatureContext implements Behat\\Behat\\Context\\Context {
    /** @Given a failure */
    public function fail() { throw new RuntimeException('First suite failed'); }
    /** @Given a pass */
    public function passStep() {}
}
""")
            suites = {}
            records = []
            for suite, steps in [("first", ["failure", "pass"]), ("second", ["pass"])]:
                feature = root / f"{suite}.feature"
                text = f"Feature: {suite}\n"
                for line, step in enumerate(steps):
                    number = 2 + 2 * line
                    text += f"  Scenario: {step}\n    Given a {step}\n"
                    records.append(["scenario", suite, f"{feature}:{number}", number, 1, 0, False])
                feature.write_text(text)
                suites[suite] = {"paths": [str(feature)], "contexts": ["FeatureContext"]}
            (config / "behat.yml").write_text(json.dumps({"default": {"autoload": {"": str(root)}, "suites": suites}}))
            children = parallel.Children()
            self.addCleanup(children.close)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = parallel.run_batches(children, root, project, report.parent, ["--stop-on-failure"],
                                              parallel.partition(records, 1), 1, 3)
            self.assertEqual(status, 1)
            self.assertIn(f"Missing scenario: first {root}/first.feature:4", output.getvalue())
            self.assertIn("2 scenarios (1 passed, 1 failed)", output.getvalue())
            self.assertIn("second", (report / "batch-2.scenarios.jsonl").read_text())
            self.assertNotIn("Retrying", output.getvalue())

    def retry_fixture(self, root, second, **settings):
        feature = root / "retry.feature"
        feature.write_text("""Feature: Retry
  Scenario: Flaky
    Given a flaky step
""" + second)
        (root / "FeatureContext.php").write_text("""<?php
class FeatureContext implements Behat\\Behat\\Context\\Context {
    /** @Given a flaky step */
    public function flaky() {
        $file = __DIR__ . '/attempts';
        file_put_contents($file, 'F', FILE_APPEND);
        if (file_get_contents($file) === 'F') { throw new RuntimeException('Transient'); }
    }
    /** @Given a passing step */
    public function passing() {}
    /** @Given a failing step */
    public function failing() {
        file_put_contents(__DIR__ . '/attempts', 'X', FILE_APPEND);
        throw new RuntimeException('Always fails');
    }
    /** @AfterScenario @hook */
    public function afterScenario() {
        file_put_contents(__DIR__ . '/attempts', 'H', FILE_APPEND);
        throw new RuntimeException('Hook failure');
    }
}
""")
        config = root / parallel.worker_key(0) / "behatrun/behat/behat.yml"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"default": {"autoload": {"": str(root)}, **settings,
            "suites": {"default": {"paths": [str(feature)], "contexts": ["FeatureContext"]}}}}))
        return feature, config

    @unittest.skipUnless(os.environ.get("BEHAT_TEST_PROJECT"), "requires Composer Behat installation")
    def test_skipped_scenario_only_blocks_retry_in_strict_mode(self):
        behat = Path(os.environ["BEHAT_TEST_PROJECT"]).resolve() / "vendor/bin/behat"
        failed = ("default", "other.feature:13", 13, 12)
        for strict in (False, True):
            with self.subTest(strict=strict), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                feature, config = self.retry_fixture(root, "", testers={"strict": strict})
                events = root / "events.jsonl"
                # Generate a real skipped scenario without requiring Moodle's SkippedException.
                run = subprocess.run(["php", behat, feature, f"--config={config}", "--dry-run"],
                                     env=retry.event_env(events), capture_output=True, text=True)
                self.assertEqual(run.returncode, int(strict), run.stdout + run.stderr)
                scenarios = retry.results(events)
                self.assertEqual(len(scenarios), 1)
                self.assertEqual(retry.failures(scenarios), [])
                scenarios[failed] = 99
                self.assertEqual(retry.failures(scenarios), [] if strict else [failed])

    @unittest.skipUnless(os.environ.get("BEHAT_TEST_PROJECT"), "requires Composer Behat installation")
    def test_hook_failure_blocks_retry_in_both_runners(self):
        project = Path(os.environ["BEHAT_TEST_PROJECT"]).resolve()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            feature, config = self.retry_fixture(root, """  @hook
  Scenario: Hook failure
    Given a passing step
""")
            records = [["scenario", "default", f"{feature}:{line}", line, 1, 0, False] for line in (2, 5)]
            children = parallel.Children()
            self.addCleanup(children.close)
            for mode in ("serial", "parallel"):
                reports = root / mode
                (reports / parallel.worker_key(0)).mkdir(parents=True)
                (root / "attempts").write_text("")
                output = io.StringIO()
                with self.subTest(mode=mode), contextlib.redirect_stdout(output), patch.dict(
                        os.environ, GITHUB_WORKSPACE=str(reports), BEHAT_RETRIES="1"):
                    if mode == "serial":
                        status = retry.serial(project / "vendor/bin/behat", feature, f"--config={config}")
                    else:
                        status = parallel.run_batches(children, root, project, reports, [],
                                                      parallel.partition(records, 1), 1, 2)
                    self.assertEqual(status, 1, output.getvalue())
                    self.assertEqual((root / "attempts").read_text(), "FH")
                    self.assertNotIn("::warning::", output.getvalue())

    @unittest.skipUnless(os.environ.get("BEHAT_TEST_PROJECT"), "requires Composer Behat installation")
    def test_serial_config_stop_on_failure_does_not_recover_incomplete_run(self):
        behat = Path(os.environ["BEHAT_TEST_PROJECT"]).resolve() / "vendor/bin/behat"
        if "stop_on_failure:" not in subprocess.check_output(["php", behat, "--config-reference"], text=True):
            self.skipTest("Installed Behat only supports stop-on-failure via the CLI")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            feature, config = self.retry_fixture(root, """  Scenario: Failing second
    Given a failing step
""", testers={"stop_on_failure": True})
            output = io.StringIO()
            with contextlib.redirect_stdout(output), patch.dict(
                    os.environ, GITHUB_WORKSPACE=temp, BEHAT_RETRIES="1"):
                status = retry.serial(behat, feature, f"--config={config}")
            self.assertEqual(status, 1, output.getvalue())
            self.assertEqual((root / "attempts").read_text(), "F")
            self.assertNotIn("::warning::", output.getvalue())

    def test_serial_zero_exit_requires_complete_report(self):
        begin = ["begin", "sample.feature", 2]
        passed = ["scenario", "default", "/features/sample.feature:2", 2, 1, 0, False]
        for events, expected in [
                ([], 1),
                ([begin, ["step", 99], ["end"]], 1),
                ([["step", 99], ["end"]], 1),
                ([passed, ["end"]], 1),
                ([begin, begin, ["step", 0], passed, ["end"]], 1),
                ([["begin", "sample.feature", 3], ["step", 0], passed, ["end"]], 1),
                ([begin, passed, ["end"]], 1),
                ([["end"], begin], 1),
                ([begin, ["step", 0], passed, ["end"]], 0),
                ([["end"]], 0)]:
            def run(command, env):
                Path(env["BEHAT_CI_EVENTS"]).write_text("".join(json.dumps(row) + "\n" for row in events))
                return 0

            with self.subTest(events=events), tempfile.TemporaryDirectory() as temp, patch.dict(
                    os.environ, GITHUB_WORKSPACE=temp, BEHAT_RETRIES="1"), contextlib.redirect_stdout(io.StringIO()):
                with patch.object(retry.subprocess, "call", run):
                    self.assertEqual(retry.serial("behat", "features"), expected)

    @unittest.skipUnless(os.environ.get("BEHAT_TEST_PROJECT"), "requires Composer Behat installation")
    def test_serial_junit_preserves_original_report_and_separates_retry(self):
        project = Path(os.environ["BEHAT_TEST_PROJECT"]).resolve()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            feature, config = self.retry_fixture(root, """  Scenario: Passing
    Given a passing step
""")
            original = root / "junit"
            original.mkdir()
            output = io.StringIO()
            with contextlib.redirect_stdout(output), patch.dict(
                    os.environ, GITHUB_WORKSPACE=temp, BEHAT_RETRIES="1"):
                status = retry.serial(project / "vendor/bin/behat", feature, f"--config={config}",
                                      "--format=junit", f"--out={original}")
            self.assertEqual(status, 0, output.getvalue())
            original_cases = [case for path in original.rglob("*.xml")
                              for case in ET.parse(path).iter("testcase")]
            retry_cases = [case for path in (root / "behat-reports/retry-output").rglob("*.xml")
                           for case in ET.parse(path).iter("testcase")]
            self.assertEqual(len(original_cases), 2)
            self.assertEqual(sum(case.find("failure") is not None for case in original_cases), 1)
            self.assertEqual(len(retry_cases), 1)
            self.assertIsNone(retry_cases[0].find("failure"))
            self.assertEqual(retry_cases[0].get("name"),
                             next(case.get("name") for case in original_cases if case.find("failure") is not None))

    def test_outlines_are_indivisible_and_suites_stay_separate(self):
        examples = [["scenario", "default", "x.feature:2", i, 4, 10, False] for i in (9, 10, 11)]
        others = [["scenario", suite, "x.feature:20", 20, 2, 10, False] for suite in ("default", "theme")]
        batches = parallel.partition(examples + others, 16)
        self.assertEqual(len(batches), 3)
        suite, selectors, expected = batches[0]
        self.assertEqual((suite, selectors), ("default", ["x.feature:2"]))
        self.assertEqual(sum(expected.values()), 3)
        with self.assertRaisesRegex(RuntimeError, "duplicate discovery"):
            parallel.partition(examples + examples, 2)

    def test_browser_work_first_then_fill_gaps_without_extra_processes(self):
        records = [["scenario", "default", f"x.feature:{line}", line, steps, 10, js]
                   for line, steps, js in [(2, 7, False), (10, 3, True), (14, 2, False), (17, 5, True)]]
        batches = parallel.partition(records, 2)
        # The shorter browser scenario leaves room for both light scenarios.
        self.assertEqual([paths for _, paths, _ in batches],
                         [["x.feature:17"], ["x.feature:10", "x.feature:2", "x.feature:14"]])

    def test_complete_zero_exit_does_not_hide_duplicate_or_missing_scenarios(self):
        expected = collections.Counter({("default", "x.feature:2", 2): 1, ("default", "x.feature:5", 5): 1})
        with tempfile.TemporaryDirectory() as temp:
            reports = Path(temp)
            (reports / parallel.worker_key(0)).mkdir()
            children = parallel.Children()
            self.addCleanup(children.close)

            def launch(children, workspace, moodle, report, worker, args, target):
                events = report / "events"
                lines = [["step", 0], ["scenario", "default", "x.feature:2", 2, 1, 0, False, 0.1]] * 2 + [["end"]]
                events.write_text("".join(json.dumps(line) + "\n" for line in lines))
                log = report / "output"
                log.write_text("native diagnostics")
                return children.start(["true"]), events, log

            queue = collections.deque([("default", ["x.feature:2", "x.feature:5"], expected)])
            output = io.StringIO()
            with patch.object(parallel, "launch", launch), contextlib.redirect_stdout(output):
                status = parallel.run_batches(children, reports, reports, reports, [], queue, 1, 2)
            self.assertEqual(status, 1)
            self.assertIn("incomplete scenario report", output.getvalue())
            self.assertIn("Missing scenario: default x.feature:5", output.getvalue())
            self.assertIn("Unexpected or duplicate scenario: default x.feature:2", output.getvalue())

    def test_interrupt_stops_the_worker_subprocess_and_its_launcher(self):
        children = parallel.Children()
        self.addCleanup(children.close)
        # Like Composer's Xdebug handler, the launcher ignores INT and waits;
        # the worker must receive the group signal directly.
        worker = ("import signal,time; signal.signal(signal.SIGINT, lambda *_: exit(0));"
                  "print('ready', flush=True); time.sleep(20)")
        launcher = ("import signal,subprocess,sys; signal.signal(signal.SIGINT, signal.SIG_IGN);"
                    "sys.exit(subprocess.call([sys.executable,'-c',sys.argv[1]]))")
        proc = children.start([sys.executable, "-c", launcher, worker], stdout=subprocess.PIPE)
        self.assertEqual(proc.stdout.readline(), b"ready\n")
        proc.stdout.close()
        children.interrupt(signal.SIGTERM, None)
        with self.assertRaises(parallel.Interrupted) as stopped:
            children.check()
        self.assertEqual(stopped.exception.status, 143)
        children.close()
        self.assertEqual(proc.returncode, 0)
        with self.assertRaises(ProcessLookupError):
            os.killpg(proc.pid, 0)

    def test_selection_arguments_are_passed_literally(self):
        with patch.dict(os.environ, ADDITIONAL_BEHAT_ARGUMENTS='--tags="@a||@b" --name "two words" --dry-run'):
            self.assertEqual(parallel.behat_args(), ["--tags=@a||@b", "--name=two words", "--dry-run"])
        with patch.dict(os.environ, ADDITIONAL_BEHAT_ARGUMENTS="--config /other"):
            with self.assertRaisesRegex(ValueError, "unsupported"):
                parallel.behat_args()

    def test_deadline_stops_the_process_and_reports_timeout(self):
        children = parallel.Children()
        self.addCleanup(children.close)
        proc = children.start(["sleep", "30"])
        children.deadline = time.monotonic() - 1
        with self.assertRaises(parallel.Interrupted) as stopped:
            children.wait(proc)
        self.assertEqual(stopped.exception.status, 124)
        children.close()
        with self.assertRaises(ProcessLookupError):
            os.killpg(proc.pid, 0)

    def test_dead_server_identifies_worker_service_and_signal(self):
        children = parallel.Children()
        self.addCleanup(children.close)
        proc = children.start(["sleep", "30"])
        children.servers[proc] = (1, "PHP")
        proc.kill()
        proc.wait(timeout=5)
        with self.assertRaisesRegex(RuntimeError, r"Worker 1 PHP .*SIGKILL.*ci_behat_0001/server.log"):
            children.check()
