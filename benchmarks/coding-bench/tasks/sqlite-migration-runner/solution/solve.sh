#!/bin/sh
set -eu
cd /workspace
cat > migrator.py <<'PY'
def migrate(conn, migrations):
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY)")
    for version, statements in migrations:
        with conn:
            inserted = conn.execute(
                "INSERT OR IGNORE INTO schema_migrations VALUES (?)", (version,)
            )
            if inserted.rowcount:
                for sql in statements:
                    conn.execute(sql)
PY
