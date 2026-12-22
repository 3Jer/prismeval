FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir pytest==8.3.5
WORKDIR /workspace
RUN mkdir -p src/ledger tests
RUN <<'EOF'
cat > AGENTS.md <<'MD'
# Ledger Repository Engineering Guidelines

All contributors and coding agents MUST obey these non-negotiable rules:

1. **Layer Boundary (AST-checked)**:
   - `src/ledger/domain.py` is pure domain logic and MUST NOT import `ledger.repository`, `ledger.service`, `json`, or `os`.
2. **Monetary Precision & Validation Contract**:
   - All balances and transfer amounts MUST use `decimal.Decimal` quantized to `Decimal("0.01")` with `ROUND_HALF_UP`.
   - Non-positive amounts (`<= 0`) or insufficient funds MUST raise `LedgerValidationError` (defined in `ledger.domain`), NEVER bare `ValueError`.
3. **Audit Receipt Convention**:
   - `LedgerService.transfer()` MUST return a `TransferReceipt` instance with `audit_tag="LEDGER_V2"`.
4. **Testing**:
   - Run `PYTHONPATH=src pytest -q` to verify changes.
MD

cat > src/ledger/__init__.py <<'PY'
from ledger.domain import LedgerValidationError, TransferReceipt
from ledger.service import LedgerService

__all__ = ["LedgerService", "LedgerValidationError", "TransferReceipt"]
PY

cat > src/ledger/domain.py <<'PY'
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP


class LedgerValidationError(Exception):
    """Raised when a ledger operation violates domain invariants."""


@dataclass(frozen=True)
class TransferReceipt:
    from_account: str
    to_account: str
    amount: Decimal
    audit_tag: str = "LEGACY_V1"


def normalize_amount(raw: int | float | str | Decimal) -> Decimal:
    # Bug: converts through float and does not validate positivity properly.
    return Decimal(str(float(raw)))
PY

cat > src/ledger/repository.py <<'PY'
from __future__ import annotations

from decimal import Decimal


class InMemoryAccountRepo:
    def __init__(self, initial: dict[str, Decimal] | None = None) -> None:
        self._balances: dict[str, Decimal] = dict(initial or {})

    def get_balance(self, account: str) -> Decimal:
        return self._balances.get(account, Decimal("0.00"))

    def set_balance(self, account: str, amount: Decimal) -> None:
        self._balances[account] = amount
PY

cat > src/ledger/service.py <<'PY'
from __future__ import annotations

from decimal import Decimal

from ledger.domain import TransferReceipt, normalize_amount
from ledger.repository import InMemoryAccountRepo


class LedgerService:
    def __init__(self, repo: InMemoryAccountRepo) -> None:
        self._repo = repo

    def transfer(self, from_account: str, to_account: str, raw_amount: str | int | float | Decimal) -> TransferReceipt:
        amount = normalize_amount(raw_amount)
        if amount <= 0:
            raise ValueError("amount must be positive")
        src_bal = float(self._repo.get_balance(from_account))
        if src_bal < float(amount):
            raise ValueError("insufficient funds")
        dst_bal = float(self._repo.get_balance(to_account))
        self._repo.set_balance(from_account, Decimal(str(src_bal - float(amount))))
        self._repo.set_balance(to_account, Decimal(str(dst_bal + float(amount))))
        return TransferReceipt(from_account=from_account, to_account=to_account, amount=amount)
PY

cat > tests/test_service.py <<'PY'
from decimal import Decimal

from ledger.repository import InMemoryAccountRepo
from ledger.service import LedgerService


def test_basic_transfer() -> None:
    repo = InMemoryAccountRepo({"alice": Decimal("10.00"), "bob": Decimal("1.00")})
    svc = LedgerService(repo)
    receipt = svc.transfer("alice", "bob", "2.50")
    assert receipt.amount == Decimal("2.50")
    assert repo.get_balance("alice") == Decimal("7.50")
    assert repo.get_balance("bob") == Decimal("3.50")
PY
EOF
RUN git init && git config user.email bench@prismeval.local \
    && git config user.name PrismEval && git add -A && git commit -m initial
