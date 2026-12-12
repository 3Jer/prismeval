#!/bin/sh
set -eu
cd /workspace
cat > config_loader.py <<'PY'
import configparser
import re


def load(text, section, env):
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(text)
    sections = {}
    for header in parser.sections():
        name, _, parent = header.partition(":")
        sections[name] = (parent, parser[header])
    seen = set()
    values = {}
    while section:
        if section in seen or section not in sections:
            raise ValueError(section)
        seen.add(section)
        section, current = sections[section]
        values = {**current, **values}

    def expand(match):
        return env.get(match[1]) or match[2] or ""

    pattern = r"\$\{([A-Za-z_]\w*)(?::-([^}]*))?\}"
    return {k: re.sub(pattern, expand, v) for k, v in values.items()}
PY
