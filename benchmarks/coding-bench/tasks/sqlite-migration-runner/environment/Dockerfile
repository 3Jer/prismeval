FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace
RUN <<'SH'
cat > migrator.py <<'PY'
def migrate(conn, migrations):
    for version, statements in migrations:
        for statement in statements:
            conn.execute(statement)
        conn.commit()
PY
SH
RUN git init && git config user.email bench@prismeval.local \
    && git config user.name PrismEval && git add -A && git commit -m initial
