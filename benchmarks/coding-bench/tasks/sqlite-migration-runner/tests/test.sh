#!/bin/sh
set -eu
echo 0 > /logs/verifier/reward.txt
cd /workspace
python - <<'PY'
import sqlite3
from migrator import migrate
db = sqlite3.connect(":memory:")
one = (1, ["CREATE TABLE t(x)", "INSERT INTO t VALUES (1)"])
migrate(db, [])
migrate(db, [one, one])
migrate(db, [one])
assert db.execute("SELECT * FROM t").fetchall() == [(1,)]
try:
    migrate(db, [(2, ["INSERT INTO t VALUES (2)"]),
        (3, ["CREATE TABLE tmp(x)", "DELETE FROM t", "INVALID"]),
        (4, ["DELETE FROM t"])])
except sqlite3.Error:
    pass
else:
    raise AssertionError("expected SQL error")
assert not db.in_transaction
assert not db.execute("SELECT name FROM sqlite_master WHERE name='tmp'").fetchall()
assert db.execute("SELECT * FROM t").fetchall() == [(1,), (2,)]
assert db.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall() == [(1,), (2,)]
migrate(db, [(3, ["INSERT INTO t VALUES (3)"])])
assert db.execute("SELECT count(*) FROM t").fetchone() == (3,)
PY
echo 1 > /logs/verifier/reward.txt
