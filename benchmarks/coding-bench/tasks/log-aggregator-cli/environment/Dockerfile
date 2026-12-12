FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace
RUN <<'SH'
cat > log_agg.py <<'PY'
print('{"counts": {}, "p95": null}')
PY
SH
RUN git init && git config user.email bench@prismeval.local \
    && git config user.name PrismEval && git add -A && git commit -m initial
