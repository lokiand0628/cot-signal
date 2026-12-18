import csv
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from cot_cross import CSV_NAME, build, weekly_nets


class CalendarWeekTests(unittest.TestCase):
    rows = [
        {"报告日": d, "铜-净": str(net), "铜-Δ净": "999"}
        for d, net in [
            ("2025-12-01", 900),
            ("2026-12-08", 10),
            ("2026-12-14", 30),
            ("2026-12-16", 20),
            ("2026-12-23", 40),
            ("2027-01-04", 50),
        ]
    ]

    def test_as_of_uses_one_snapshot_per_week(self):
        self.assertEqual(weekly_nets(self.rows, "铜-净", "2026-12-14"),
                         {date(2026, 12, 7): 10, date(2026, 12, 14): 30})
        self.assertEqual(list(weekly_nets(self.rows, "铜-净", "2026-12-16").values()), [10, 20])

    def test_cli_report_uses_weekly_delta_and_handles_missing_previous_week(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (Path(tmp) / CSV_NAME).open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=self.rows[0])
                writer.writeheader()
                writer.writerows(self.rows)
            with patch.dict(os.environ, {"COT_OUTPUT_DIR": tmp}):
                report = build("2026-12-16", use_price=False)
                row = next(line for line in report.splitlines() if line.startswith("| 铜 |"))
                self.assertIn("| +10（增） |", row)
                self.assertNotIn("999", row)
                self.assertNotIn("周二报告日", report)
                missing = build("2027-01-04", use_price=False)
                row = next(line for line in missing.splitlines() if line.startswith("| 铜 |"))
                self.assertEqual(row.split("|")[3].strip(), "—")
