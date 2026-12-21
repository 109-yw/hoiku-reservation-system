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

            with (report_dir / "guardian_summary.csv").open(
                encoding="utf-8-sig", newline=""
            ) as source:
                guardian_rows = list(csv.DictReader(source))
            for row in guardian_rows:
                attempted_count = (
                    int(row["confirmed_count"])
                    + int(row["failed_waitlist_count"])
                    + int(row["cancelled_count"])
                )
                self.assertEqual(int(row["attempted_count"]), attempted_count)
                expected_rate = (
                    round(int(row["confirmed_count"]) / attempted_count * 100, 1)
                    if attempted_count > 0
                    else 0.0
                )
                self.assertEqual(float(row["success_rate"]), expected_rate)

    def test_fifo_mode_promotes_first_candidate_without_offer_but_accumulates_points(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            database_path = temp_path / "fifo.db"
            report_dir = temp_path / "fifo_reports"

            metadata = generate_scenario(
                database_path, report_dir, seed=20261101, mode="fifo"
            )

            self.assertEqual(metadata["mode"], "fifo")
            with closing(sqlite3.connect(database_path)) as connection:
                offer_count = connection.execute(
                    "SELECT COUNT(*) FROM waitlist_offers"
                ).fetchone()[0]
                point_ledger_count = connection.execute(
                    "SELECT COUNT(*) FROM point_ledger"
                ).fetchone()[0]
                point_sum = connection.execute(
                    "SELECT SUM(priority_points) FROM guardians"
                ).fetchone()[0]
                point_reason_counts = dict(
                    connection.execute(
                        """
                        SELECT reason, COUNT(*)
                        FROM point_ledger
                        GROUP BY reason
                        """
                    ).fetchall()
                )
                daily_waitlisted = connection.execute(
                    """
                    SELECT care_date, COUNT(*)
                    FROM reservations
                    WHERE status = 'waitlisted'
                    GROUP BY care_date
                    """
                ).fetchall()

            self.assertEqual(offer_count, 0)
            self.assertEqual(point_ledger_count, 101)
            self.assertEqual(point_sum, 66)
            self.assertEqual(point_reason_counts["conflict_lose"], 90)
            self.assertEqual(point_reason_counts["waitlist_promoted"], 11)
            self.assertTrue(daily_waitlisted)
            self.assertTrue(all(count == 5 for _, count in daily_waitlisted))


if __name__ == "__main__":
    unittest.main()
