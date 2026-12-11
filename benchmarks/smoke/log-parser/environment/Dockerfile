FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace
RUN <<'SH'
cat > parser.py <<'PY'
def count_errors(lines):
    return sum(line.split(' ')[0] in {'ERROR', 'WARN'} for line in lines)
PY
SH
RUN git init && git config user.email smoke@prismeval.local \
    && git config user.name PrismEval && git add -A && git commit -m initial
