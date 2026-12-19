"""Check SQLite counter types and bounds before aggregation or new spending."""

from datetime import date


def data_meter_ok(db, first: date | None = None) -> bool:
    """Old read-only databases may predate the usage and short-lived hold tables."""
    tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "public_request_usage" in tables:
        prefix = "day >= ? AND day < ? AND " if first else ""
        args = (first.isoformat(), first.isoformat()[:7] + "-32") if first else ()
        if db.execute(f"""
            SELECT 1 FROM public_request_usage WHERE {prefix}(
                typeof(day) != 'text' OR date(day, '+0 days') IS NOT day OR typeof(source_key) != 'text'
                OR typeof(attempts) != 'integer' OR attempts NOT BETWEEN 1 AND 1000
                OR typeof(body_bytes) != 'integer' OR body_bytes NOT BETWEEN 0 AND 1000000000000
            ) LIMIT 1
        """, args).fetchone():
            return False
    if "public_request_hold" in tables and db.execute("""
        SELECT 1 FROM public_request_hold WHERE
            typeof(remaining) != 'integer' OR remaining != 1 OR date(day, '+0 days') IS NOT day
            OR typeof(expires) != 'text' OR datetime(expires) IS NULL
        LIMIT 1
    """).fetchone():
        return False
    return True


def model_meter_ok(db, first: date | None = None) -> bool:
    prefix = "started >= ? AND started < ? AND " if first else ""
    args = (first.isoformat(), first.isoformat()[:7] + "-32") if first else ()
    return not db.execute(f"""
        SELECT 1 FROM claude_research_call WHERE {prefix}(
            typeof(started) != 'text' OR datetime(started) IS NULL
            OR date(substr(started, 1, 10), '+0 days') IS NOT substr(started, 1, 10)
            OR typeof(reserved_micros) != 'integer' OR reserved_micros NOT BETWEEN 0 AND 10000000
            OR (actual_micros IS NOT NULL AND
                (typeof(actual_micros) != 'integer' OR actual_micros NOT BETWEEN 0 AND 1000000000000))
        ) LIMIT 1
    """, args).fetchone()
