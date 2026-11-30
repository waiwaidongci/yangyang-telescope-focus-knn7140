from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


def test_focus_events_migration_defines_idempotent_receipts():
    sql = (MIGRATIONS / "003_focus_events.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE focus_events" in sql
    assert "PRIMARY KEY (run_id, seq)" in sql
    assert "CREATE UNIQUE INDEX focus_receipt" in sql
    assert "WHERE receipt_id IS NOT NULL" in sql
    assert "CHECK (kind IN ('confirmation','late_report','scan_receipt'))" in sql


def test_migration_files_are_ordered_and_named():
    names = sorted(path.name for path in MIGRATIONS.glob("*.sql"))
    assert names[:2] == ["001_schema.sql", "002_indexes.sql"]
    assert "003_focus_events.sql" in names
