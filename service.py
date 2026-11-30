from dataclasses import dataclass
from datetime import date
import re
import threading

from models import ServiceError

_ASCII_DIGITS_RE = re.compile(r"^[0-9]+$")
_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_TIER1_MARKER_RE = re.compile(r"pay[iIİı]ng (?:for|off):", re.IGNORECASE)


@dataclass
class _Invoice:
    invoice_id: str
    due_date: str
    amount_cents: int
    status: str = "UNPAID"
    settled_by_payment_id: str | None = None

    def to_dict(self) -> dict:
        return {
            "invoice_id": self.invoice_id,
            "due_date": self.due_date,
            "amount_cents": self.amount_cents,
            "status": self.status,
            "settled_by_payment_id": self.settled_by_payment_id,
        }


def _parse_positive_cents(raw: str) -> int:
    value = raw.strip()
    if not _ASCII_DIGITS_RE.fullmatch(value):
        raise ServiceError(400, "invalid_input")
    amount = int(value)
    if amount <= 0:
        raise ServiceError(400, "invalid_input")
    return amount


def _parse_due_date(raw: str) -> str:
    value = raw.strip()
    if not _DATE_RE.fullmatch(value):
        raise ServiceError(400, "invalid_input")
    year = int(value[:4])
    month = int(value[5:7])
    day = int(value[8:10])
    try:
        date(year, month, day)
    except ValueError as exc:
        raise ServiceError(400, "invalid_input") from exc
    return value


def _parse_invoice_row(row: object) -> _Invoice:
    if not isinstance(row, str):
        raise ServiceError(400, "invalid_input")
    parts = row.split(", ")
    if len(parts) != 3:
        raise ServiceError(400, "invalid_input")
    invoice_id = parts[0].strip()
    if not (1 <= len(invoice_id) <= 64):
        raise ServiceError(400, "invalid_input")
    due_date = _parse_due_date(parts[1])
    amount_cents = _parse_positive_cents(parts[2])
    return _Invoice(
        invoice_id=invoice_id,
        due_date=due_date,
        amount_cents=amount_cents,
    )


def _validate_and_parse_payment(
    payment: object, forgiveness: object, key: object
) -> tuple[str, int, str, str, int, str | None]:
    if not isinstance(payment, str):
        raise ServiceError(400, "invalid_input")
    if isinstance(forgiveness, bool) or not isinstance(forgiveness, int) or forgiveness < 0:
        raise ServiceError(400, "invalid_input")
    if key is not None:
        if not isinstance(key, str) or not (1 <= len(key) <= 64):
            raise ServiceError(400, "invalid_input")

    parts = payment.split(", ")
    if len(parts) < 2:
        raise ServiceError(400, "invalid_input")
    payment_id = parts[0].strip()
    if not (1 <= len(payment_id) <= 64):
        raise ServiceError(400, "invalid_input")
    amount_cents = _parse_positive_cents(parts[1])
    memo = ", ".join(parts[2:]) if len(parts) > 2 else ""
    canonical_payment = payment.strip()
    return payment_id, amount_cents, memo, canonical_payment, forgiveness, key


class ReconciliationService:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._invoices: dict[str, _Invoice] = {}
        self._idempotency_cache: dict[str, tuple[tuple[str, int], dict]] = {}

    def register_invoices(self, invoices: list[str]) -> tuple[int, dict]:
        if not isinstance(invoices, list) or not invoices:
            raise ServiceError(400, "invalid_input")

        parsed: list[_Invoice] = []
        seen_in_batch: set[str] = set()
        for row in invoices:
            inv = _parse_invoice_row(row)
            if inv.invoice_id in seen_in_batch:
                raise ServiceError(409, "duplicate_invoice")
            seen_in_batch.add(inv.invoice_id)
            parsed.append(inv)

        with self._lock:
            for inv in parsed:
                if inv.invoice_id in self._invoices:
                    raise ServiceError(409, "duplicate_invoice")
            for inv in parsed:
                self._invoices[inv.invoice_id] = inv

        return 201, {"registered_count": len(parsed)}

    def _find_match(
        self,
        payment_amount: int,
        memo: str,
        forgiveness: int,
        staged_paid: dict[str, str] | None = None,
    ) -> tuple[_Invoice, str] | None:
        excluded = staged_paid if staged_paid is not None else {}

        def is_unpaid(inv: _Invoice) -> bool:
            return inv.status == "UNPAID" and inv.invoice_id not in excluded

        # Tier 1: Explicit ID marker in memo (left to right).
        for match in _TIER1_MARKER_RE.finditer(memo):
            start = match.end()
            comma_idx = memo.find(",", start)
            raw_id = memo[start:] if comma_idx == -1 else memo[start:comma_idx]
            candidate_id = raw_id.strip()
            inv = self._invoices.get(candidate_id)
            if inv is not None and is_unpaid(inv):
                return inv, "id"

        unpaid = [inv for inv in self._invoices.values() if is_unpaid(inv)]
        if not unpaid:
            return None

        # Tier 2: Exact amount match.
        exact_candidates = [
            inv for inv in unpaid if inv.amount_cents == payment_amount
        ]
        if exact_candidates:
            winner = min(
                exact_candidates,
                key=lambda inv: (
                    inv.due_date,
                    abs(inv.amount_cents - payment_amount),
                    inv.invoice_id,
                ),
            )
            return winner, "exact"

        # Tier 3: Fuzzy amount match (only when forgiveness > 0).
        if forgiveness > 0:
            fuzzy_candidates = [
                inv
                for inv in unpaid
                if abs(inv.amount_cents - payment_amount) <= forgiveness
            ]
            if fuzzy_candidates:
                winner = min(
                    fuzzy_candidates,
                    key=lambda inv: (
                        inv.due_date,
                        abs(inv.amount_cents - payment_amount),
                        inv.invoice_id,
                    ),
                )
                return winner, "fuzzy"

        return None

    def _evaluate_payment(
        self,
        payment: object,
        forgiveness: object,
        key: object,
        staged_paid: dict[str, str],
        staged_idempotency: dict[str, tuple[tuple[str, int], dict]],
    ) -> tuple[int, dict]:
        (
            payment_id,
            amount_cents,
            memo,
            canonical_payment,
            validated_forgiveness,
            validated_key,
        ) = _validate_and_parse_payment(payment, forgiveness, key)
        canonical_payload = (canonical_payment, validated_forgiveness)

        if validated_key is not None:
            cached = staged_idempotency.get(validated_key)
            if cached is None:
                cached = self._idempotency_cache.get(validated_key)
            if cached is not None:
                cached_payload, cached_response = cached
                if cached_payload != canonical_payload:
                    raise ServiceError(409, "idempotency_conflict")
                return 200, dict(cached_response)

        matched = self._find_match(
            amount_cents, memo, validated_forgiveness, staged_paid=staged_paid
        )
        if matched is not None:
            inv, tier_used = matched
            staged_paid[inv.invoice_id] = payment_id
            status = 201
            body = {
                "status": "MATCHED",
                "payment_id": payment_id,
                "settled_invoice_id": inv.invoice_id,
                "tier_used": tier_used,
                "message": (
                    f"Payment {payment_id} paid {amount_cents} "
                    f"for invoice {inv.invoice_id} due on {inv.due_date}"
                ),
            }
        else:
            status = 200
            body = {
                "status": "UNMATCHED",
                "payment_id": payment_id,
                "settled_invoice_id": None,
                "tier_used": None,
                "message": f"Payment {payment_id} could not be matched to any invoice",
            }

        if validated_key is not None:
            staged_idempotency[validated_key] = (canonical_payload, dict(body))

        return status, dict(body)

    def _commit_staged(
        self,
        staged_paid: dict[str, str],
        staged_idempotency: dict[str, tuple[tuple[str, int], dict]],
    ) -> None:
        for invoice_id, payment_id in staged_paid.items():
            inv = self._invoices[invoice_id]
            inv.status = "PAID"
            inv.settled_by_payment_id = payment_id
        self._idempotency_cache.update(staged_idempotency)

    def reconcile_payment(
        self, payment: str, forgiveness: int = 0, key: str | None = None
    ) -> tuple[int, dict]:
        with self._lock:
            staged_paid: dict[str, str] = {}
            staged_idempotency: dict[str, tuple[tuple[str, int], dict]] = {}
            status, body = self._evaluate_payment(
                payment, forgiveness, key, staged_paid, staged_idempotency
            )
            self._commit_staged(staged_paid, staged_idempotency)
            return status, body

    def list_invoices(self) -> tuple[int, list[dict]]:
        with self._lock:
            ordered = sorted(
                self._invoices.values(),
                key=lambda inv: (inv.due_date, inv.invoice_id),
            )
            return 200, [inv.to_dict() for inv in ordered]

    def reconcile_batch(self, payments: list[dict]) -> tuple[int, dict]:
        if not isinstance(payments, list) or not payments:
            raise ServiceError(400, "invalid_input")

        with self._lock:
            staged_paid: dict[str, str] = {}
            staged_idempotency: dict[str, tuple[tuple[str, int], dict]] = {}
            results: list[dict] = []

            for row in payments:
                if not isinstance(row, dict):
                    raise ServiceError(400, "invalid_input")
                if "payment" not in row or not set(row).issubset(
                    {"payment", "forgiveness", "key"}
                ):
                    raise ServiceError(400, "invalid_input")

                row_status, row_body = self._evaluate_payment(
                    row["payment"],
                    row.get("forgiveness", 0),
                    row.get("key", None),
                    staged_paid,
                    staged_idempotency,
                )
                results.append({"status": row_status, "body": row_body})

            self._commit_staged(staged_paid, staged_idempotency)
            return 200, {"results": results}
