from psycopg.types.json import Jsonb


SUMMARY = "run_id, seq, kind, star_id, payload, receipt_id, created_at"


def append(conn, run_id, kind, star_id, payload, actor_id, receipt_id=None):
    """Append an event at the next per-run sequence.

    A repeated receipt is idempotent: the existing row is returned and no new
    sequence is consumed, so retries never advance the plan twice.
    """
    if receipt_id is not None:
        existing = conn.execute(
            f"SELECT {SUMMARY} FROM focus_events WHERE run_id=%s AND receipt_id=%s",
            (run_id, receipt_id),
        ).fetchone()
        if existing is not None:
            return existing, False
    row = conn.execute(
        f"""INSERT INTO focus_events(run_id,seq,kind,star_id,payload,receipt_id,created_by)
        VALUES (%s,
            COALESCE((SELECT max(seq) FROM focus_events WHERE run_id=%s), 0) + 1,
            %s,%s,%s,%s,%s)
        RETURNING {SUMMARY}""",
        (run_id, run_id, kind, star_id, Jsonb(payload), receipt_id, actor_id),
    ).fetchone()
    return row, True


def ledger(conn, run_id):
    return conn.execute(
        f"SELECT {SUMMARY} FROM focus_events WHERE run_id=%s ORDER BY seq", (run_id,),
    ).fetchall()
