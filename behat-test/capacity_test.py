import contextlib
import csv
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import capacity


class CapacityTest(unittest.TestCase):
    def test_cpu_shares_use_host_ticks_and_ignore_exited_and_new_processes(self):
        previous = {"php": {(10, 4): 500, (11, 4): 600}, "db": {"db": 850}}
        current = {"php": {(10, 7): 2, (11, 4): 900}, "db": {"db": 900}, "selenium": {"grid": 40}}
        self.assertEqual(capacity.cpu_shares(previous, current, 1000), {"php_cpu_pct": 30, "db_cpu_pct": 5})

    def test_summary_separates_overlapping_phases_and_execution_samples(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            metrics = root / "metrics"
            metrics.mkdir()
            events = [dict(event=event, time=stamp) for event, stamp in [
                ("selenium-start", 0), ("selenium-ready", 40), ("selenium-wait", 60),
                ("selenium-available", 60.2), ("db-start", 1), ("db-ready", 30),
                ("db-wait", 25), ("db-available", 31), ("execute", 92), ("end", 115)]]
            events += [dict(event="batch-done", worker=1, time=t, scenarios=n) for t, n in [(100, 2), (114, 3)]]
            (metrics / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
            with patch.object(capacity, "container_cgroups", return_value={}), \
                    patch.object(capacity.urllib.request, "urlopen", side_effect=OSError), \
                    patch.object(capacity.time, "sleep", side_effect=lambda _: (root / "stopping").touch()):
                capacity.sample(root)
            with (metrics / "samples.csv").open() as source:
                reader = csv.DictReader(source)
                sample = next(reader)
                fields = reader.fieldnames
            with (metrics / "samples.csv").open("w") as out:
                writer = csv.DictWriter(out, fields)
                writer.writeheader()
                for t, ram in [(90, 12), (104, 1200), (117, 100)]:
                    writer.writerow(dict(sample, time=t, ram_available_mib=ram))
            output = io.StringIO()
            with patch.dict(os.environ, {"BEHAT_WORKERS": "2"}, clear=True), contextlib.redirect_stdout(output):
                capacity.summary(root)
            report = output.getvalue()
            self.assertIn("40.0s", report)
            self.assertIn("0.2s", report)
            self.assertIn("Database launch to ready (overlaps setup) | 29.0s", report)
            self.assertIn("Time blocked waiting for database | 6.0s", report)
            self.assertIn("| 1 | 5 | 22.0s |", report)
            self.assertIn("1200.0 MiB", report)
            self.assertIn("database container memory | unavailable", report)
