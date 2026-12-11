FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace
RUN <<'SH'
cat > normalizer.py <<'PY'
def normalize(data):
    if isinstance(data, dict):
        return dict(sorted(data.items()))
    return data
PY
SH
RUN git init && git config user.email smoke@prismeval.local \
    && git config user.name PrismEval && git add -A && git commit -m initial
