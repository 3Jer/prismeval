FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace
RUN <<'SH'
cat > config_loader.py <<'PY'
import configparser


def load(text, section, env):
    parser = configparser.ConfigParser()
    parser.read_string(text)
    return dict(parser[section])
PY
SH
RUN git init && git config user.email bench@prismeval.local \
    && git config user.name PrismEval && git add -A && git commit -m initial
