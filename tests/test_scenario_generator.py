import csv
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from generate_test_scenario import generate_scenario


class TestScenarioGenerator(unittest.TestCase):
    def test_generates_full_open_days_with_waitlist_and_cancellations(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            database_path = temp_path / "scenario.db"
            report_dir = temp_path / "reports"

            metadata = generate_scenario(database_path, report_dir, seed=20261101)

            self.assertEqual(metadata["open_days"], 18)
            self.assertEqual(metadata["reservation_count_per_day"], 15)
            self.assertEqual(metadata["active_confirmed_per_day"], 15)
            self.assertEqual(metadata["remaining_waitlist_per_day"], 5)
            self.assertEqual(metadata["cancelled_per_day"], 1)

            with closing(sqlite3.connect(database_path)) as connection:
                status_counts = dict(
                    connection.execute(
                        "SELECT status, COUNT(*) FROM reservations GROUP BY status"
                    ).fetchall()
                )
                daily_confirmed = connection.execute(
                    """
                    SELECT care_date, COUNT(*)
                    FROM reservations
                    WHERE status = 'confirmed'
                    GROUP BY care_date
                    """
                ).fetchall()
                daily_waitlisted = connection.execute(
                    """
                    SELECT care_date, COUNT(*)
                    FROM reservations
                    WHERE status = 'waitlisted'
                    GROUP BY care_date
                    """
                ).fetchall()
                daily_cancelled = connection.execute(
                    """
                    SELECT care_date, COUNT(*)
                    FROM reservations
                    WHERE status = 'cancelled'
                    GROUP BY care_date
                    """
                ).fetchall()

            self.assertEqual(status_counts, {
                "cancelled": 18,
                "confirmed": 270,
                "waitlisted": 90,
            })
            self.assertTrue(daily_confirmed)
            self.assertTrue(all(count == 15 for _, count in daily_confirmed))
            self.assertTrue(daily_waitlisted)
            self.assertTrue(all(count == 5 for _, count in daily_waitlisted))
            self.assertTrue(daily_cancelled)
            self.assertTrue(all(count == 1 for _, count in daily_cancelled))

            with (report_dir / "daily_summary.csv").open(
                encoding="utf-8-sig", newline=""
            ) as source:
                rows = list(csv.DictReader(source))
            self.assertEqual(len(rows), 18)
            self.assertTrue(
                all(row["active_confirmed_count"] == "15" for row in rows)
            )
            self.assertTrue(
                all(row["remaining_waitlist_count"] == "5" for row in rows)
            )


if __name__ == "__main__":
    unittest.main()
