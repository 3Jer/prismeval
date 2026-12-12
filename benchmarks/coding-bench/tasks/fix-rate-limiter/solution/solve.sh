#!/bin/sh
set -eu
cd /workspace
cat > rate_limiter.py <<'PY'
from collections import defaultdict, deque


class Limiter:
    def __init__(self, limit, window):
        self.limit = limit
        self.window = window
        self.calls = defaultdict(deque)

    def allow(self, key, now):
        queue = self.calls[key]
        while queue and queue[0] <= now - self.window:
            queue.popleft()
        if len(queue) >= self.limit:
            return False
        queue.append(now)
        return True
PY
