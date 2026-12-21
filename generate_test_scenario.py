from __future__ import annotations

import argparse
import csv
import json
import random
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from hoiku import initialize_database, initialize_reservation_attempts


ROOT = Path(__file__).resolve().parent
DEFAULT_DATABASE = ROOT / "test_scenario.db"
DEFAULT_REPORT_DIR = ROOT / "test_scenario_reports"
START_DATE = date(2026, 11, 1)
END_DATE = date(2026, 11, 28)
ACTIVE_CONFIRMED_COUNT = 14
CAPACITY = 15
WAITLIST_CANDIDATE_COUNT = 6
REMAINING_WAITLIST_COUNT = 5
SIBLING_PAIR_PROBABILITY = 0.85
SINGLE_SIBLING_PROBABILITY = 0.10


def _age_class(
    connection: sqlite3.Connection, birth_date: str, care_date: str
) -> sqlite3.Row:
    birth = date.fromisoformat(birth_date)
    care = date.fromisoformat(care_date)
    age_months = (care.year - birth.year) * 12 + care.month - birth.month
    row = connection.execute(
        """
        SELECT age_class_id, staff_cost, hourly_fee_yen
        FROM age_classes
        WHERE ? >= min_age_months AND ? < max_age_months
        ORDER BY age_class_id
        LIMIT 1
        """,
        (age_months, age_months),
    ).fetchone()
    if row is None:
        raise RuntimeError(f"Age class not found for child born {birth_date}")
    return row


def _insert_reservation(
    connection: sqlite3.Connection,
    child_id: int,
    care_date: str,
    status: str,
    created_at: str,
) -> int:
    child = connection.execute(
        "SELECT birth_date FROM children WHERE child_id = ?",
        (child_id,),
    ).fetchone()
    age_class = _age_class(connection, child["birth_date"], care_date)
    cursor = connection.execute(
        """
        INSERT INTO reservations (
            child_id, care_date, start_hour, end_hour, age_class_id,
            staff_cost, fee_yen, status, created_at, updated_at
        ) VALUES (?, ?, 9, 17, ?, ?, ?, ?, ?, ?)
        """,
        (
            child_id,
            care_date,
            age_class["age_class_id"],
            age_class["staff_cost"],
            age_class["hourly_fee_yen"] * 8,
            status,
            created_at,
            created_at,
        ),
    )
    return cursor.lastrowid


def _insert_full_day_hours(
    connection: sqlite3.Connection, reservation_id: int, care_date: str
) -> None:
    connection.executemany(
        """
        INSERT INTO reservation_hours (reservation_id, care_date, hour)
        VALUES (?, ?, ?)
        """,
        (
            (reservation_id, care_date, 9),
            (reservation_id, care_date, 13),
        ),
    )


def _select_children(
    rng: random.Random,
    children: list[sqlite3.Row],
    sibling_pairs: list[tuple[int, int]],
) -> list[int]:
    child_ids = [row["child_id"] for row in children]
    selected: list[int] = []
    mode = rng.random()

    if sibling_pairs and mode < SIBLING_PAIR_PROBABILITY:
        pair = rng.choice(sibling_pairs)
        selected.extend(pair)
    elif sibling_pairs and mode < (
        SIBLING_PAIR_PROBABILITY + SINGLE_SIBLING_PROBABILITY
    ):
        selected.append(rng.choice(rng.choice(sibling_pairs)))

    while len(selected) < ACTIVE_CONFIRMED_COUNT:
        candidate = rng.choice(child_ids)
        if candidate not in selected:
            selected.append(candidate)

    remaining = [child_id for child_id in child_ids if child_id not in selected]
    selected.extend(rng.sample(remaining, WAITLIST_CANDIDATE_COUNT + 1))
    return selected


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def generate_scenario(
    database_path: Path = DEFAULT_DATABASE,
    report_dir: Path = DEFAULT_REPORT_DIR,
    seed: int = 20261101,
    mode: str = "normal",
) -> dict[str, Any]:
    if mode not in {"normal", "fifo"}:
        raise ValueError("mode must be 'normal' or 'fifo'")
    database_path = database_path.resolve()
    report_dir = report_dir.resolve()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    report_dir.mkdir(parents=True, exist_ok=True)
    if database_path.exists():
        database_path.unlink()

    initialize_database(database_path)
    initialize_reservation_attempts(database_path)
    rng = random.Random(seed)

    daily_rows: list[dict[str, Any]] = []
    child_detail_rows: list[dict[str, Any]] = []
    child_summary: dict[int, dict[str, Any]] = {}
    guardian_summary: dict[int, dict[str, Any]] = {}

    with closing(sqlite3.connect(database_path, timeout=10)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                "UPDATE guardians SET priority_points = 0"
            )
            connection.execute("DELETE FROM point_ledger")
            connection.commit()
        except Exception:
            connection.rollback()
            raise

        children = connection.execute(
            """
            SELECT child_id, guardian_id, name, birth_date
            FROM children
            ORDER BY child_id
            """
        ).fetchall()
        by_guardian: dict[int, list[int]] = {}
        for child in children:
            by_guardian.setdefault(child["guardian_id"], []).append(child["child_id"])
        sibling_pairs = [
            tuple(child_ids)
            for child_ids in by_guardian.values()
            if len(child_ids) >= 2
            for child_ids in [child_ids[:2]]
        ]

        guardians = connection.execute(
            "SELECT guardian_id, name FROM guardians ORDER BY guardian_id"
        ).fetchall()
        for guardian in guardians:
            guardian_summary[guardian["guardian_id"]] = {
                "guardian_id": guardian["guardian_id"],
                "name": guardian["name"],
                "priority_points": 0,
                "failed_waitlist_count": 0,
                "accepted_count": 0,
                "fifo_promoted_count": 0,
                "confirmed_count": 0,
                "cancelled_count": 0,
            }

        open_dates = [
            row["care_date"]
            for row in connection.execute(
                """
                SELECT care_date FROM operating_days
                WHERE care_date BETWEEN ? AND ? AND is_open = 1
                ORDER BY care_date
                """,
                (START_DATE.isoformat(), END_DATE.isoformat()),
            ).fetchall()
        ]

        for care_date in open_dates:
            created_at = f"{care_date} 08:00:00"
            selected = _select_children(rng, children, sibling_pairs)
            active_ids = selected[:ACTIVE_CONFIRMED_COUNT]
            source_id = selected[ACTIVE_CONFIRMED_COUNT]
            candidate_ids = selected[ACTIVE_CONFIRMED_COUNT + 1:]

            active_reservations: list[int] = []
            for child_id in active_ids:
                reservation_id = _insert_reservation(
                    connection, child_id, care_date, "confirmed", created_at
                )
                _insert_full_day_hours(connection, reservation_id, care_date)
                active_reservations.append(reservation_id)
                _add_child_detail(
                    child_detail_rows, child_summary, connection,
                    reservation_id, child_id, care_date, "confirmed", "active"
                )

            source_reservation_id = _insert_reservation(
                connection, source_id, care_date, "cancelled", created_at
            )
            connection.execute(
                """
                INSERT INTO cancellations (
                    reservation_id, cancel_type, cancelled_at,
                    refund_rate, refund_yen, cancel_fee_yen
                ) VALUES (?, 'guardian', ?, 0, 0, 0)
                """,
                (source_reservation_id, f"{care_date} 08:30:00"),
            )
            _add_child_detail(
                child_detail_rows, child_summary, connection,
                source_reservation_id, source_id, care_date,
                "cancelled", "cancelled_source"
            )

            candidate_reservations: list[int] = []
            for index, child_id in enumerate(candidate_ids):
                reservation_id = _insert_reservation(
                    connection, child_id, care_date, "waitlisted", created_at
                )
                attempted_at_ms = int(
                    datetime.fromisoformat(created_at).timestamp() * 1000
                ) + index * 1000 + rng.randint(0, 999)
                connection.execute(
                    """
                    INSERT INTO reservation_attempts (
                        reservation_id, attempted_at_ms
                    ) VALUES (?, ?)
                    """,
                    (reservation_id, attempted_at_ms),
                )
                candidate_reservations.append(reservation_id)

            if mode == "normal":
                accepted_id = connection.execute(
                    """
                    SELECT r.reservation_id
                    FROM reservations r
                    JOIN reservation_attempts a ON a.reservation_id = r.reservation_id
                    JOIN children c ON c.child_id = r.child_id
                    JOIN guardians g ON g.guardian_id = c.guardian_id
                    WHERE r.reservation_id IN ({})
                    ORDER BY g.priority_points DESC,
                             a.attempted_at_ms ASC, r.reservation_id ASC
                    LIMIT 1
                    """.format(",".join("?" for _ in candidate_reservations)),
                    candidate_reservations,
                ).fetchone()["reservation_id"]
            else:
                accepted_id = connection.execute(
                    """
                    SELECT r.reservation_id
                    FROM reservations r
                    JOIN reservation_attempts a ON a.reservation_id = r.reservation_id
                    WHERE r.reservation_id IN ({})
                    ORDER BY a.attempted_at_ms ASC, r.reservation_id ASC
                    LIMIT 1
                    """.format(",".join("?" for _ in candidate_reservations)),
                    candidate_reservations,
                ).fetchone()["reservation_id"]

            dispatch_id = None
            if mode == "normal":
                cursor = connection.execute(
                    """
                    INSERT INTO waitlist_dispatches (
                        cancelled_reservation_id, care_date, start_hour, end_hour,
                        status, created_at, resolved_at
                    ) VALUES (?, ?, 9, 17, 'filled', ?, ?)
                    """,
                    (
                        source_reservation_id,
                        care_date,
                        created_at,
                        f"{care_date} 08:31:00",
                    ),
                )
                dispatch_id = cursor.lastrowid

                connection.executemany(
                    """
                    INSERT INTO waitlist_dispatch_participants (
                        dispatch_id, reservation_id, offered
                    ) VALUES (?, ?, ?)
                    """,
                    (
                        (
                            dispatch_id,
                            reservation_id,
                            1 if reservation_id == accepted_id else 0,
                        )
                        for reservation_id in candidate_reservations
                    ),
                )

            connection.execute(
                """
                UPDATE reservations
                SET status = 'confirmed', updated_at = ?
                WHERE reservation_id = ?
                """,
                (f"{care_date} 08:31:00", accepted_id),
            )
            _insert_full_day_hours(connection, accepted_id, care_date)
            if mode == "normal":
                connection.execute(
                    """
                    INSERT INTO waitlist_offers (
                        reservation_id, offered_at, respond_by, status,
                        responded_at, dispatch_id
                    ) VALUES (?, ?, ?, 'accepted', ?, ?)
                    """,
                    (
                        accepted_id,
                        f"{care_date} 08:31:00",
                        f"{care_date} 09:01:00",
                        f"{care_date} 08:35:00",
                        dispatch_id,
                    ),
                )

            accepted_guardian = connection.execute(
                """
                SELECT c.guardian_id, g.priority_points
                FROM reservations r
                JOIN children c ON c.child_id = r.child_id
                JOIN guardians g ON g.guardian_id = c.guardian_id
                WHERE r.reservation_id = ?
                """,
                (accepted_id,),
            ).fetchone()
            balance = accepted_guardian["priority_points"]
            if balance > 0:
                connection.execute(
                    """
                    INSERT INTO point_ledger (
                        guardian_id, delta, balance_after, reason, reservation_id
                    ) VALUES (?, ?, 0, 'waitlist_promoted', ?)
                    """,
                    (
                        accepted_guardian["guardian_id"],
                        -balance,
                        accepted_id,
                    ),
                )
            connection.execute(
                "UPDATE guardians SET priority_points = 0 WHERE guardian_id = ?",
                (accepted_guardian["guardian_id"],),
            )
            if mode == "normal":
                guardian_summary[accepted_guardian["guardian_id"]]["accepted_count"] += 1
            else:
                guardian_summary[accepted_guardian["guardian_id"]][
                    "fifo_promoted_count"
                ] += 1

            for reservation_id in candidate_reservations:
                if reservation_id == accepted_id:
                    _add_child_detail(
                        child_detail_rows, child_summary, connection,
                        reservation_id,
                        None,
                        care_date,
                        "confirmed",
                        "fifo_promoted" if mode == "fifo" else "accepted",
                    )
                    continue
                guardian = connection.execute(
                    """
                    SELECT c.guardian_id, g.priority_points
                    FROM reservations r
                    JOIN children c ON c.child_id = r.child_id
                    JOIN guardians g ON g.guardian_id = c.guardian_id
                    WHERE r.reservation_id = ?
                    """,
                    (reservation_id,),
                ).fetchone()
                balance_after = guardian["priority_points"] + 1
                connection.execute(
                    "UPDATE guardians SET priority_points = ? WHERE guardian_id = ?",
                    (balance_after, guardian["guardian_id"]),
                )
                connection.execute(
                    """
                    INSERT INTO point_ledger (
                        guardian_id, delta, balance_after, reason, reservation_id
                    ) VALUES (?, 1, ?, 'conflict_lose', ?)
                    """,
                    (guardian["guardian_id"], balance_after, reservation_id),
                )
                guardian_summary[guardian["guardian_id"]][
                    "failed_waitlist_count"
                ] += 1
                _add_child_detail(
                    child_detail_rows, child_summary, connection,
                    reservation_id, None, care_date, "waitlisted", "remaining_waitlist"
                )

            daily_rows.append(
                {
                    "care_date": care_date,
                    "capacity": CAPACITY,
                    "reservation_count": 15,
                    "active_confirmed_count": 15,
                    "initial_waitlist_count": WAITLIST_CANDIDATE_COUNT,
                    "remaining_waitlist_count": REMAINING_WAITLIST_COUNT,
                    "accepted_waitlist_count": 1,
                    "offer_count": 1 if mode == "normal" else 0,
                    "mode": mode,
                    "cancelled_count": 1,
                    "full": "yes",
                }
            )

        connection.commit()

        for guardian in guardians:
            guardian_id = guardian["guardian_id"]
            points = connection.execute(
                "SELECT priority_points FROM guardians WHERE guardian_id = ?",
                (guardian_id,),
            ).fetchone()[0]
            guardian_summary[guardian_id]["priority_points"] = points
            guardian_summary[guardian_id]["confirmed_count"] = (
                connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM reservations r
                    JOIN children c ON c.child_id = r.child_id
                    WHERE c.guardian_id = ? AND r.status = 'confirmed'
                    """,
                    (guardian_id,),
                ).fetchone()[0]
            )
            guardian_summary[guardian_id]["cancelled_count"] = (
                connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM reservations r
                    JOIN children c ON c.child_id = r.child_id
                    WHERE c.guardian_id = ? AND r.status = 'cancelled'
                    """,
                    (guardian_id,),
                ).fetchone()[0]
            )
            attempted_count = (
                guardian_summary[guardian_id]["confirmed_count"]
                + guardian_summary[guardian_id]["failed_waitlist_count"]
                + guardian_summary[guardian_id]["cancelled_count"]
            )
            guardian_summary[guardian_id]["attempted_count"] = attempted_count
            guardian_summary[guardian_id]["success_rate"] = (
                round(
                    guardian_summary[guardian_id]["confirmed_count"]
                    / attempted_count
                    * 100,
                    1,
                )
                if attempted_count > 0
                else 0.0
            )

        for row in child_detail_rows:
            child_id = row["child_id"]
            summary = child_summary[child_id]
            summary["confirmed_count"] += (
                1 if row["status"] == "confirmed" else 0
            )
            summary["cancelled_count"] += (
                1 if row["status"] == "cancelled" else 0
            )
            summary["waitlisted_count"] += (
                1 if row["status"] == "waitlisted" else 0
            )
            summary["failed_waitlist_count"] += (
                1 if row["role"] == "remaining_waitlist" else 0
            )
            if row["status"] == "confirmed":
                summary["confirmed_dates"].append(row["care_date"])

    _write_csv(
        report_dir / "daily_summary.csv",
        [
            "care_date", "capacity", "reservation_count", "active_confirmed_count",
            "initial_waitlist_count", "remaining_waitlist_count",
            "accepted_waitlist_count", "offer_count", "mode",
            "cancelled_count", "full",
        ],
        daily_rows,
    )
    _write_csv(
        report_dir / "child_detail.csv",
        [
            "reservation_id", "care_date", "child_id", "child_name",
            "guardian_id", "status", "role",
        ],
        child_detail_rows,
    )
    child_summary_rows = []
    for summary in sorted(child_summary.values(), key=lambda row: row["child_id"]):
        summary["confirmed_dates"] = ";".join(summary["confirmed_dates"])
        child_summary_rows.append(summary)
    _write_csv(
        report_dir / "child_summary.csv",
        [
            "child_id", "child_name", "guardian_id", "confirmed_count",
            "cancelled_count", "waitlisted_count", "failed_waitlist_count",
            "confirmed_dates",
        ],
        child_summary_rows,
    )
    _write_csv(
        report_dir / "guardian_summary.csv",
        [
            "guardian_id", "name", "priority_points",
            "failed_waitlist_count", "accepted_count", "fifo_promoted_count",
            "confirmed_count", "cancelled_count", "attempted_count",
            "success_rate",
        ],
        list(guardian_summary.values()),
    )
    metadata = {
        "database": str(database_path),
        "report_dir": str(report_dir),
        "seed": seed,
        "mode": mode,
        "period": {
            "start": START_DATE.isoformat(),
            "end": END_DATE.isoformat(),
        },
        "initial_priority_points": 0,
        "open_days": len(open_dates),
        "reservation_count_per_day": 15,
        "active_confirmed_per_day": 15,
        "remaining_waitlist_per_day": 5,
        "cancelled_per_day": 1,
    }
    (report_dir / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return metadata


def _add_child_detail(
    detail_rows: list[dict[str, Any]],
    child_summary: dict[int, dict[str, Any]],
    connection: sqlite3.Connection,
    reservation_id: int,
    child_id: int | None,
    care_date: str,
    status: str,
    role: str,
) -> None:
    if child_id is None:
        child = connection.execute(
            """
            SELECT c.child_id, c.guardian_id, c.name
            FROM reservations r
            JOIN children c ON c.child_id = r.child_id
            WHERE r.reservation_id = ?
            """,
            (reservation_id,),
        ).fetchone()
    else:
        child = connection.execute(
            "SELECT child_id, guardian_id, name FROM children WHERE child_id = ?",
            (child_id,),
        ).fetchone()
    child_summary.setdefault(
        child["child_id"],
        {
            "child_id": child["child_id"],
            "child_name": child["name"],
            "guardian_id": child["guardian_id"],
            "confirmed_count": 0,
            "cancelled_count": 0,
            "waitlisted_count": 0,
            "failed_waitlist_count": 0,
            "confirmed_dates": [],
        },
    )
    detail_rows.append(
        {
            "reservation_id": reservation_id,
            "care_date": care_date,
            "child_id": child["child_id"],
            "child_name": child["name"],
            "guardian_id": child["guardian_id"],
            "status": status,
            "role": role,
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="11月1日〜11月28日のテストシナリオを生成"
    )
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--report-dir", type=Path, default=DEFAULT_REPORT_DIR)
    parser.add_argument("--seed", type=int, default=20261101)
    parser.add_argument("--mode", choices=("normal", "fifo"), default="normal")
    args = parser.parse_args()
    metadata = generate_scenario(
        args.database, args.report_dir, args.seed, args.mode
    )
    print(json.dumps(metadata, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
