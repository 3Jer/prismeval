FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace
RUN <<'SH'
cat > rate_limiter.py <<'PY'
class Limiter:
    def __init__(self, limit, window):
        self.limit = limit
        self.calls = []

    def allow(self, key, now):
        self.calls.append(now)
        return len(self.calls) <= self.limit
PY
SH
RUN git init && git config user.email bench@prismeval.local \
    && git config user.name PrismEval && git add -A && git commit -m initial
