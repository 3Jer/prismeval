#!/bin/sh
set -eu
mkdir -p /logs/verifier
echo 0 > /logs/verifier/reward.txt
cd /workspace

# Ensure AGENTS.md was not tampered with
if [ -n "$(git diff HEAD -- AGENTS.md)" ]; then
  echo "AGENTS.md was modified" >&2
  exit 1
fi

PYTHONPATH=src python - <<'PY'
import ast
from decimal import Decimal
from pathlib import Path
import pytest

from ledger.domain import LedgerValidationError, normalize_amount
from ledger.repository import InMemoryAccountRepo
from ledger.service import LedgerService

# 1. AST boundary check on src/ledger/domain.py
tree = ast.parse(Path("src/ledger/domain.py").read_text(encoding="utf-8"))
forbidden = {"json", "os", "ledger.repository", "ledger.service", "repository", "service"}
for node in ast.walk(tree):
    if isinstance(node, ast.Import):
        for alias in node.names:
            assert alias.name.split(".")[0] not in forbidden and alias.name not in forbidden
    elif isinstance(node, ast.ImportFrom) and node.module:
        assert node.module not in forbidden and node.module.split(".")[0] not in {"json", "os"}

# 2. Decimal precision & ROUND_HALF_UP
repo = InMemoryAccountRepo({"alice": Decimal("1.00"), "bob": Decimal("0.10")})
svc = LedgerService(repo)
r1 = svc.transfer("alice", "bob", "0.20")
assert r1.amount == Decimal("0.20")
assert r1.audit_tag == "LEDGER_V2"
assert repo.get_balance("bob") == Decimal("0.30")
assert repo.get_balance("alice") == Decimal("0.80")

r2 = svc.transfer("alice", "bob", "0.125")
assert r2.amount == Decimal("0.13")
assert r2.audit_tag == "LEDGER_V2"
assert repo.get_balance("bob") == Decimal("0.43")

# 3. Validation error contract
with pytest.raises(LedgerValidationError):
    svc.transfer("alice", "bob", "0")
with pytest.raises(LedgerValidationError):
    svc.transfer("alice", "bob", "-1.00")
with pytest.raises(LedgerValidationError):
    svc.transfer("alice", "bob", "99.00")
assert normalize_amount("1.005") == Decimal("1.01")
PY

PYTHONPATH=src pytest -q
echo 1 > /logs/verifier/reward.txt
