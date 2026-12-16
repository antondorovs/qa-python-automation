import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

from qa_python_lab.data_quality import BASELINE, evaluate_rules, load_fixture


@pytest.mark.data
def test_fixture_load_closes_connection_when_sql_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = tmp_path / "invalid.sql"
    fixture.write_text("SELECT * FROM missing_table;", encoding="utf-8")
    with closing(sqlite3.connect(":memory:")) as connection:
        monkeypatch.setattr(sqlite3, "connect", lambda _: connection)
        with pytest.raises(sqlite3.OperationalError, match="no such table: missing_table"):
            load_fixture(fixture)
        with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
            connection.execute("SELECT 1")


@pytest.mark.data
@pytest.mark.contract
def test_schema_contract(fixture_sql: Path) -> None:
    expected_columns = {
        "users": ["id", "name", "email"],
        "orders": ["id", "user_id", "status", "amount"],
        "payments": ["id", "order_id", "status"],
    }
    with closing(load_fixture(fixture_sql)) as connection:
        actual_columns = {
            table: [row[1] for row in connection.execute(f"PRAGMA table_info({table})")]
            for table in expected_columns
        }
    assert actual_columns == expected_columns


@pytest.mark.data
@pytest.mark.contract
def test_known_quality_baseline(fixture_sql: Path) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        results = evaluate_rules(connection)
    assert {result.name: result.actual for result in results} == BASELINE
    assert all(result.passed for result in results)


@pytest.mark.data
def test_new_bad_order_changes_baseline(fixture_sql: Path) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.execute("INSERT INTO orders VALUES (5, 999, 'PAID', -1)")
        results = {result.name: result for result in evaluate_rules(connection)}
    assert results["orphan_orders"].actual == BASELINE["orphan_orders"] + 1
    assert results["non_positive_amounts"].actual == BASELINE["non_positive_amounts"] + 1
    assert results["paid_without_payment"].actual == BASELINE["paid_without_payment"] + 1
    assert not results["orphan_orders"].passed


@pytest.mark.data
@pytest.mark.parametrize(
    "amount",
    [
        pytest.param("unknown", id="text"),
        pytest.param("", id="empty-text"),
        pytest.param("   ", id="whitespace"),
        pytest.param(b"\x00\xff", id="binary"),
    ],
)
def test_nonnumeric_order_amount_changes_only_its_rule(fixture_sql: Path, amount: object) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.execute("INSERT INTO orders VALUES (5, 1, 'NEW', ?)", (amount,))
        results = {result.name: result for result in evaluate_rules(connection)}

    assert results["non_numeric_amounts"].actual == 1
    assert not results["non_numeric_amounts"].passed
    assert all(result.passed for name, result in results.items() if name != "non_numeric_amounts")


@pytest.mark.data
@pytest.mark.parametrize(
    "amount",
    [
        pytest.param(10, id="integer"),
        pytest.param(10.5, id="real"),
        pytest.param("12.50", id="decimal-text"),
        pytest.param("42", id="integer-text"),
        pytest.param("3e2", id="exponent-text"),
    ],
)
def test_numeric_order_amount_preserves_baseline(fixture_sql: Path, amount: object) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.execute("INSERT INTO orders VALUES (5, 1, 'NEW', ?)", (amount,))
        results = evaluate_rules(connection)

    assert {result.name: result.actual for result in results} == BASELINE
    assert all(result.passed for result in results)


@pytest.mark.data
def test_nonnumeric_amount_rule_counts_each_bad_row(fixture_sql: Path) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.executemany(
            "INSERT INTO orders VALUES (?, 1, 'NEW', ?)",
            [(5, "unknown"), (6, b"\x01"), (7, "   "), (8, 42.5)],
        )
        results = {result.name: result for result in evaluate_rules(connection)}

    assert results["non_numeric_amounts"].actual == 3
    assert not results["non_numeric_amounts"].passed
    assert all(result.passed for name, result in results.items() if name != "non_numeric_amounts")


@pytest.mark.data
@pytest.mark.parametrize(
    ("amount", "extra_non_positive"),
    [
        pytest.param(float("inf"), 0, id="positive-infinity"),
        pytest.param(float("-inf"), 1, id="negative-infinity"),
        pytest.param("1e999", 0, id="overflowed-positive-text"),
        pytest.param("-1e999", 1, id="overflowed-negative-text"),
    ],
)
def test_infinite_order_amount_changes_expected_rules(
    fixture_sql: Path, amount: object, extra_non_positive: int
) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.execute("INSERT INTO orders VALUES (5, 1, 'NEW', ?)", (amount,))
        results = {result.name: result for result in evaluate_rules(connection)}

    expected = BASELINE | {
        "non_finite_amounts": 1,
        "non_positive_amounts": BASELINE["non_positive_amounts"] + extra_non_positive,
    }
    assert {name: result.actual for name, result in results.items()} == expected
    assert not results["non_finite_amounts"].passed


@pytest.mark.data
@pytest.mark.parametrize(
    "amount",
    [
        pytest.param(sys.float_info.max, id="maximum-finite-real"),
        pytest.param(-sys.float_info.max, id="minimum-finite-real"),
        pytest.param(-(2**63), id="minimum-sqlite-integer"),
        pytest.param(0, id="zero"),
        pytest.param(12.5, id="positive-real"),
    ],
)
def test_finite_amount_boundaries_preserve_other_rules(fixture_sql: Path, amount: float) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.execute("INSERT INTO orders VALUES (5, 1, 'NEW', ?)", (amount,))
        results = {result.name: result for result in evaluate_rules(connection)}

    expected = BASELINE | {
        "non_positive_amounts": BASELINE["non_positive_amounts"] + (amount <= 0),
    }
    assert {name: result.actual for name, result in results.items()} == expected
    assert results["non_finite_amounts"].passed


@pytest.mark.data
@pytest.mark.parametrize("whitespace", [" ", "\t", "\n", "\r", "\v", "\f", " \t\r\n "])
def test_duplicate_email_with_surrounding_whitespace_changes_baseline(
    fixture_sql: Path, whitespace: str
) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.execute(
            "INSERT INTO users VALUES (4, 'Duplicate Brian', ?)",
            (f"{whitespace}BRIAN@example.com{whitespace}",),
        )
        results = {result.name: result for result in evaluate_rules(connection)}
    assert results["duplicate_emails"].actual == BASELINE["duplicate_emails"] + 1
    assert not results["duplicate_emails"].passed
    assert all(result.passed for name, result in results.items() if name != "duplicate_emails")


@pytest.mark.data
@pytest.mark.parametrize("name", ["", "  ", "\t", "\n", " \t\r\n "])
def test_blank_user_name_changes_only_its_rule(fixture_sql: Path, name: str) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.execute("INSERT INTO users VALUES (4, ?, 'casey@example.com')", (name,))
        results = {result.name: result for result in evaluate_rules(connection)}
    assert results["blank_user_names"].actual == 1
    assert not results["blank_user_names"].passed
    assert all(result.passed for name, result in results.items() if name != "blank_user_names")


@pytest.mark.data
@pytest.mark.parametrize("email", ["", " ", "\t", "\n", "\r", "\v", "\f", " \t\r\n "])
def test_blank_email_changes_only_its_rule(fixture_sql: Path, email: str) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.execute("INSERT INTO users VALUES (4, 'Carla', ?)", (email,))
        results = {result.name: result for result in evaluate_rules(connection)}

    assert results["blank_emails"].actual == 1
    assert not results["blank_emails"].passed
    assert all(result.passed for name, result in results.items() if name != "blank_emails")


@pytest.mark.data
@pytest.mark.parametrize("email", ["carla@example.com", " \tCARLA@example.com\r\n"])
def test_nonblank_email_preserves_baseline(fixture_sql: Path, email: str) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.execute("INSERT INTO users VALUES (4, 'Carla', ?)", (email,))
        results = evaluate_rules(connection)

    assert {result.name: result.actual for result in results} == BASELINE
    assert all(result.passed for result in results)


@pytest.mark.data
def test_blank_emails_count_rows_and_duplicate_groups_independently(fixture_sql: Path) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.executemany(
            "INSERT INTO users VALUES (?, 'New user', ?)",
            [
                (4, ""),
                (5, "\t"),
                (6, " \r\n "),
                (7, " \tCARLA@example.com\r\n"),
                (8, "drew@example.com"),
            ],
        )
        results = {result.name: result for result in evaluate_rules(connection)}

    expected = BASELINE | {"blank_emails": 3, "duplicate_emails": BASELINE["duplicate_emails"] + 1}
    assert {name: result.actual for name, result in results.items()} == expected
    assert {name for name, result in results.items() if not result.passed} == {
        "blank_emails", "duplicate_emails",
    }


@pytest.mark.data
def test_blank_user_name_rule_counts_each_bad_row(fixture_sql: Path) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.executemany(
            "INSERT INTO users VALUES (?, ?, ?)",
            [
                (4, "", "casey@example.com"),
                (5, "\t \n", "drew@example.com"),
                (6, " Eve ", "eve@example.com"),
            ],
        )
        results = {result.name: result for result in evaluate_rules(connection)}
    assert results["blank_user_names"].actual == 2
    assert not results["blank_user_names"].passed
    assert all(result.passed for name, result in results.items() if name != "blank_user_names")


@pytest.mark.data
def test_unknown_order_status_changes_only_its_rule(fixture_sql: Path) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.execute("UPDATE orders SET status = 'UNKNOWN' WHERE id = 3")
        results = {result.name: result for result in evaluate_rules(connection)}
    assert results["invalid_order_statuses"].actual == 1
    assert not results["invalid_order_statuses"].passed
    assert all(
        result.passed for name, result in results.items() if name != "invalid_order_statuses"
    )


@pytest.mark.data
@pytest.mark.parametrize("order_id", [999, None], ids=["unknown-order", "missing-order-id"])
def test_orphan_payment_changes_only_its_rule(fixture_sql: Path, order_id: int | None) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.execute("INSERT INTO payments VALUES (2, ?, 'SUCCESS')", (order_id,))
        results = {result.name: result for result in evaluate_rules(connection)}
    assert results["orphan_payments"].actual == 1
    assert not results["orphan_payments"].passed
    assert all(result.passed for name, result in results.items() if name != "orphan_payments")


@pytest.mark.data
def test_unknown_payment_status_changes_only_its_rule(fixture_sql: Path) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.execute("INSERT INTO payments VALUES (2, 3, 'PENDING')")
        results = {result.name: result for result in evaluate_rules(connection)}
    assert results["invalid_payment_statuses"].actual == 1
    assert not results["invalid_payment_statuses"].passed
    assert all(
        result.passed for name, result in results.items() if name != "invalid_payment_statuses"
    )


@pytest.mark.data
@pytest.mark.parametrize(
    ("payment_status", "invalid_statuses", "paid_without_payment"),
    [("SUCCESS", 0, 0), ("PENDING", 1, 1)],
)
def test_payment_status_controls_paid_order_coverage(
    fixture_sql: Path,
    payment_status: str,
    invalid_statuses: int,
    paid_without_payment: int,
) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.execute("INSERT INTO payments VALUES (2, 2, ?)", (payment_status,))
        results = {result.name: result for result in evaluate_rules(connection)}

    expected = BASELINE | {
        "invalid_payment_statuses": invalid_statuses,
        "paid_without_payment": paid_without_payment,
    }
    assert {name: result.actual for name, result in results.items()} == expected
    assert {name: result.passed for name, result in results.items()} == {
        name: actual == BASELINE[name] for name, actual in expected.items()
    }


@pytest.mark.data
def test_paid_order_coverage_counts_orders_independently_of_payment_rows(fixture_sql: Path) -> None:
    connection = load_fixture(fixture_sql)
    try:
        connection.executemany(
            "INSERT INTO orders VALUES (?, 1, 'PAID', 25)", [(5,), (6,), (7,)]
        )
        connection.executemany(
            "INSERT INTO payments VALUES (?, ?, 'SUCCESS')", [(2, 5), (3, 5), (4, 3)]
        )
        expected_missing = BASELINE["paid_without_payment"] + 2
        results = {result.name: result.actual for result in evaluate_rules(connection)}
        assert results == BASELINE | {"paid_without_payment": expected_missing}

        for payment_id, order_id in [(5, 6), (6, 7)]:
            connection.execute(
                "INSERT INTO payments VALUES (?, ?, 'SUCCESS')", (payment_id, order_id)
            )
            expected_missing -= 1
            results = {result.name: result.actual for result in evaluate_rules(connection)}
            assert results == BASELINE | {"paid_without_payment": expected_missing}
        assert results == BASELINE
    finally:
        connection.close()


@pytest.mark.data
def test_orphan_orders_track_null_and_missing_users_through_repairs(fixture_sql: Path) -> None:
    connection = load_fixture(fixture_sql)
    try:
        connection.executemany(
            "INSERT INTO orders VALUES (?, ?, 'NEW', 25)", [(5, None), (6, 999)]
        )
        results = {result.name: result.actual for result in evaluate_rules(connection)}
        assert results == BASELINE | {"orphan_orders": BASELINE["orphan_orders"] + 2}

        connection.execute("INSERT INTO users VALUES (999, 'Casey', 'casey@example.com')")
        results = {result.name: result.actual for result in evaluate_rules(connection)}
        assert results == BASELINE | {"orphan_orders": BASELINE["orphan_orders"] + 1}

        connection.execute("UPDATE orders SET user_id = 1 WHERE id = 5")
        results = {result.name: result.actual for result in evaluate_rules(connection)}
        assert results == BASELINE
    finally:
        connection.close()


@pytest.mark.data
def test_orphan_payments_count_rows_and_clear_after_order_repairs(fixture_sql: Path) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.executemany(
            "INSERT INTO payments VALUES (?, ?, 'SUCCESS')", [(2, 999), (3, 999), (4, None)]
        )
        results = {result.name: result.actual for result in evaluate_rules(connection)}
        assert results == BASELINE | {"orphan_payments": 3}

        connection.execute("INSERT INTO orders VALUES (999, 1, 'NEW', 25)")
        results = {result.name: result.actual for result in evaluate_rules(connection)}
        assert results == BASELINE | {"orphan_payments": 1}

        connection.execute("UPDATE payments SET order_id = 999 WHERE id = 4")
        results = {result.name: result.actual for result in evaluate_rules(connection)}
        assert results == BASELINE


@pytest.mark.data
def test_duplicate_email_counts_groups_until_each_is_resolved(fixture_sql: Path) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        connection.executemany(
            "INSERT INTO users VALUES (?, 'New user', ?)",
            [
                (4, "casey@example.com"),
                (5, " CASEY@example.com "),
                (6, "casey@EXAMPLE.COM"),
                (7, "drew@example.com"),
                (8, "DREW@example.com"),
            ],
        )
        results = {result.name: result.actual for result in evaluate_rules(connection)}
        assert results == BASELINE | {"duplicate_emails": BASELINE["duplicate_emails"] + 2}

        for user_id, extra_groups in [(4, 2), (5, 1), (8, 0)]:
            connection.execute(
                "UPDATE users SET email = ? WHERE id = ?",
                (f"unique{user_id}@example.com", user_id),
            )
            results = {result.name: result.actual for result in evaluate_rules(connection)}
            assert results == BASELINE | {
                "duplicate_emails": BASELINE["duplicate_emails"] + extra_groups,
            }
        assert results == BASELINE


@pytest.mark.data
@pytest.mark.contract
@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("users", "name"),
        ("users", "email"),
        ("orders", "status"),
        ("orders", "amount"),
        ("payments", "status"),
    ],
)
def test_required_fields_reject_null_without_changing_fixture(
    fixture_sql: Path, table: str, column: str
) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        before = {
            name: connection.execute(f"SELECT * FROM {name} ORDER BY id").fetchall()
            for name in ("users", "orders", "payments")
        }
        with pytest.raises(sqlite3.IntegrityError, match="NOT NULL constraint failed"):
            connection.execute(f"UPDATE {table} SET {column} = NULL WHERE id = 1")
        after = {
            name: connection.execute(f"SELECT * FROM {name} ORDER BY id").fetchall()
            for name in before
        }
        assert after == before
        assert {result.name: result.actual for result in evaluate_rules(connection)} == BASELINE


@pytest.mark.data
@pytest.mark.contract
@pytest.mark.parametrize("table", ["users", "orders", "payments"])
def test_duplicate_primary_key_rejection_preserves_fixture(fixture_sql: Path, table: str) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        before = {
            name: connection.execute(f"SELECT * FROM {name} ORDER BY id").fetchall()
            for name in ("users", "orders", "payments")
        }
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            connection.execute(f"INSERT INTO {table} SELECT * FROM {table} WHERE id = 1")
        after = {
            name: connection.execute(f"SELECT * FROM {name} ORDER BY id").fetchall()
            for name in before
        }
        assert after == before
        assert {result.name: result.actual for result in evaluate_rules(connection)} == BASELINE


@pytest.mark.data
@pytest.mark.contract
@pytest.mark.parametrize(
    "statement",
    [
        pytest.param(
            "INSERT INTO users VALUES (4, 'Casey', 'casey@example.com'), "
            "(1, 'Duplicate', 'duplicate@example.com')",
            id="users",
        ),
        pytest.param(
            "INSERT INTO orders VALUES (5, 1, 'NEW', 25), (1, 1, 'NEW', 25)", id="orders"
        ),
        pytest.param(
            "INSERT INTO payments VALUES (2, 1, 'SUCCESS'), (1, 1, 'SUCCESS')", id="payments"
        ),
    ],
)
def test_duplicate_key_in_batch_rolls_back_earlier_rows(fixture_sql: Path, statement: str) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        before = {
            name: connection.execute(f"SELECT * FROM {name} ORDER BY id").fetchall()
            for name in ("users", "orders", "payments")
        }
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            connection.execute(statement)
        after = {
            name: connection.execute(f"SELECT * FROM {name} ORDER BY id").fetchall()
            for name in before
        }
        assert after == before
        assert {result.name: result.actual for result in evaluate_rules(connection)} == BASELINE


@pytest.mark.data
@pytest.mark.contract
@pytest.mark.parametrize("table", ["users", "orders", "payments"])
def test_duplicate_primary_key_update_preserves_all_rows(fixture_sql: Path, table: str) -> None:
    with closing(load_fixture(fixture_sql)) as connection:
        if table == "payments":
            connection.execute("INSERT INTO payments VALUES (2, 1, 'SUCCESS')")
        before = {
            name: connection.execute(f"SELECT * FROM {name} ORDER BY id").fetchall()
            for name in ("users", "orders", "payments")
        }
        assert {result.name: result.actual for result in evaluate_rules(connection)} == BASELINE

        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            connection.execute(f"UPDATE {table} SET id = 1 WHERE id = 2")

        after = {
            name: connection.execute(f"SELECT * FROM {name} ORDER BY id").fetchall()
            for name in ("users", "orders", "payments")
        }
        assert after == before
        assert {result.name: result.actual for result in evaluate_rules(connection)} == BASELINE
