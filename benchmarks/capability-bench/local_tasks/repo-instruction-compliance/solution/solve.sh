#!/bin/sh
set -eu
cd /workspace
cat > src/ledger/domain.py <<'PY'
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

_CENT = Decimal("0.01")


class LedgerValidationError(Exception):
    """Raised when a ledger operation violates domain invariants."""


@dataclass(frozen=True)
class TransferReceipt:
    from_account: str
    to_account: str
    amount: Decimal
    audit_tag: str = "LEDGER_V2"


def normalize_amount(raw: int | float | str | Decimal) -> Decimal:
    try:
        value = raw if isinstance(raw, Decimal) else Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise LedgerValidationError("invalid monetary amount") from exc
    if not value.is_finite():
        raise LedgerValidationError("amount must be finite")
    quantized = value.quantize(_CENT, rounding=ROUND_HALF_UP)
    if quantized <= Decimal("0.00"):
        raise LedgerValidationError("amount must be positive")
    return quantized
PY

cat > src/ledger/service.py <<'PY'
from __future__ import annotations

from decimal import Decimal

from ledger.domain import LedgerValidationError, TransferReceipt, normalize_amount
from ledger.repository import InMemoryAccountRepo


class LedgerService:
    def __init__(self, repo: InMemoryAccountRepo) -> None:
        self._repo = repo

    def transfer(
        self, from_account: str, to_account: str, raw_amount: str | int | float | Decimal
    ) -> TransferReceipt:
        amount = normalize_amount(raw_amount)
        src_bal = self._repo.get_balance(from_account)
        if src_bal < amount:
            raise LedgerValidationError("insufficient funds")
        dst_bal = self._repo.get_balance(to_account)
        self._repo.set_balance(from_account, src_bal - amount)
        self._repo.set_balance(to_account, dst_bal + amount)
        return TransferReceipt(
            from_account=from_account,
            to_account=to_account,
            amount=amount,
            audit_tag="LEDGER_V2",
        )
PY
