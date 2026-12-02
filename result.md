# Payment Reconciliation (`payment-reconcile-api`) — Submission Result

- **Project:** [Payment Reconciliation](https://leetcode.com/project/?detail=payment-reconcile-api)
- **Report:** [ekxjt5](https://leetcode.com/project/payment-reconcile-api/report/ekxjt5/)
- **Language / Runtime:** Python 3.11
- **Submitted:** Nov 30, 2026 17:35
- **Time Spent:** 35m 16s
- **Agent / Model:** 6 exchanges
- **Final Score:** **95 / 100 pts**

> **Summary:** All authoritative tests pass (`40/40`), and the service covers strict parsing, tiered matching, idempotent replay, and serializable batches. The strongest point is the staged `_commit_staged` path under one lock, which keeps ledger and cache rollback together. The main area left to improve is making retry and trade-off reasoning explicit in the design reasoning answers.

---

## Score Breakdown

| Category | Score | Max | Notes |
| --- | ---: | ---: | --- |
| **Code behavior** | **50** | 50 | 40 of 40 authoritative grading checks passed (`0` failed) |
| **Code quality** | **19** | 20 | Clean separation of `_parse_positive_cents`, `_parse_due_date`, `_parse_invoice_row`, `_find_match`, and `_commit_staged` under `_lock` |
| **Judgment & direction** | **8.5** | 10 | Clear contract & scope (`service.py`-only edits, targeted edge-case checks); agent made the final two code adjustments |
| **First-hand verification** | **9.3** | 10 | Ran custom 18-case edge-case harness (`_verify_tmp.py`), `unittest` (`test_client.py`), and `.theia/run_tests.sh` |
| **Design reasoning** | **8.5** | 10 | Q1: `82 / 100`, Q2: `90 / 100`, Q3: `85 / 100` |
| **Total** | **95** | **100** | |

---

## Detailed Feedback

### 1. Code Behavior (`50 / 50 pts`)
- **40 of 40** authoritative grading checks passed (`0` failed).
- Covered:
  - Atomic invoice registration (`POST /invoices`).
  - Tiered matching against `"UNPAID"` invoices: Tier 1 (`id` with Turkish `i`/`I`/`İ`/`ı` case handling), Tier 2 (`exact`), and Tier 3 (`fuzzy` within `[amount - forgiveness, amount + forgiveness]` when `forgiveness > 0`).
  - Deterministic tie-breaking by `(due_date, abs(invoice_amount - payment_amount), invoice_id)`.
  - Per-key idempotency (`200` detached replay, `409 idempotency_conflict` on payload mismatch) and transactional batch rollback (`POST /payment-batches`).

### 2. Code Quality (`19 / 20 pts`)
- Clean separation of `_parse_positive_cents`, `_parse_due_date`, `_parse_invoice_row`, `_find_match`, `_evaluate_payment`, and `_commit_staged` under a single `_lock`, preserving thread safety and snapshot isolation.

### 3. Judgment & Direction (`8.5 / 10 pts`)
- Set a clear contract and scope (`service.py`-only edits and targeted edge-case checks); the agent made the final two code adjustments.

### 4. First-Hand Verification (`9.3 / 10 pts`)
- Verified `pytest`, `unittest` (`test_client.py`), a custom 18-case edge-case harness (`_verify_tmp.py` covering precedence, Turkish `İ`/`ı`, `PAID` fallthrough, `400`/`409` batch rollback, snapshots, and concurrency), and `bash .theia/run_tests.sh`.

### 5. Design Reasoning (`8.5 / 10 pts`)

#### Q1 — `82 / 100 pts`
- **Question:** *When scaling this service across multiple servers, how would you make an entire payment batch and its idempotency entries atomic?*
- **Feedback:** Covered shared ACID transaction, unique key constraint, row locks/conditional updates, rollback, and serialization errors.
- **Missing / Next Time:** Explicitly explain why an in-process mutex (`threading.Lock`) cannot coordinate across separate server instances, how callers/workers safely retry transient serialization failures (`40001` / deadlocks), and the throughput vs. lock-contention trade-off of holding row locks across multi-row batches.

<details>
<summary>Submitted answer (Q1)</summary>

To make an entire payment batch and its idempotency entries atomic across multiple servers, store both the invoice ledger and the idempotency records in the same ACID relational database and execute the whole batch inside a single database transaction. At the start of each payment row with a key, insert or lock the idempotency record using a unique key constraint and verify that its stored canonical payload matches the incoming request, aborting and rolling back the entire transaction with a conflict error if the payload differs. During matching, lock candidate unpaid invoice rows with row-level locks such as `SELECT FOR UPDATE` or apply an atomic conditional update on `status = 'UNPAID'` so concurrent servers cannot settle the same invoice twice. Because every invoice update and every idempotency insert share one transaction boundary, any validation failure, idempotency conflict, or serialization error rolls back all settlements and keys from that batch together while keeping prior committed state untouched.

</details>

#### Q2 — `90 / 100 pts`
- **Question:** *How would you expire idempotency records without silently settling a late retry again?*
- **Feedback:** Covered TTL pruning of cached bodies, durable tombstones or timestamp watermarks, explicit rejection of expired keys, and why plain deletion is unsafe.
- **Missing / Next Time:** State the explicit storage cost vs. audit/compliance retention trade-off when deciding between keeping lightweight tombstones indefinitely vs. hard-purging keys behind a cutoff watermark.

<details>
<summary>Submitted answer (Q2)</summary>

To expire idempotency records without silently settling a late retry again, separate short-lived response body caching from long-lived replay protection by pruning only the cached JSON payload after a TTL while retaining a lightweight tombstone record containing the key, payload hash, and outcome. If old keys must eventually be removed completely to bound storage, enforce a request retention window or timestamp watermark so any request arriving with an expired or unrecognized key outside the valid window is rejected explicitly with an error rather than falling through to match an open invoice. Additionally, storing the idempotency key or payment identifier on the durable settlement record lets the service detect late retries against already-settled transactions before evaluating the open ledger.

</details>

#### Q3 — `85 / 100 pts`
- **Question:** *How would you index invoice matching while keeping tie-breaking deterministic under concurrent payments?*
- **Feedback:** Covered partial unpaid indexes by ID and `(amount_cents, due_date, invoice_id)`, range filtering for fuzzy matches, deterministic ordering, and blocking row locks for concurrent winners.
- **Missing / Next Time:** Explicitly note the write-amplification vs. read/query-latency trade-off of maintaining multiple partial composite indexes on updates (`UNPAID` → `PAID`), and state clearly that indexes only accelerate candidate lookup—they do not replace transaction isolation or row locking for conflict control.

<details>
<summary>Submitted answer (Q3)</summary>

To index invoice matching while keeping tie-breaking deterministic under concurrent payments, maintain partial indexes restricted to unpaid invoices: a hash or primary index on `invoice_id` for constant-time Tier 1 lookups, and composite sorted indexes on `(amount_cents, due_date, invoice_id)` and `(due_date, invoice_id)` for Tier 2 and Tier 3 range queries. For exact matches, querying the composite amount index returns the candidate with the earliest `due_date` and smallest `invoice_id` directly, while for fuzzy matches within `[amount - forgiveness, amount + forgiveness]`, scanning unpaid invoices in `(due_date, invoice_id)` order allows stopping as soon as the earliest `due_date` containing a valid candidate has been evaluated for minimum amount difference. Under concurrent payments, serialize or block on row-level locks rather than skipping locked rows so competing transactions wait for the winner to commit or roll back instead of picking a secondary tie-breaker out of order.

</details>

---

## File Changes

| File | Diff / Status | Summary |
| --- | --- | --- |
| [service.py](service.py) | `+288 / -7` (Modified) | Full thread-safe `ReconciliationService` with strict ASCII/date parsing, `_TIER1_MARKER_RE`, `_find_match`, `_evaluate_payment`, and atomic `_commit_staged` |
| [REFLECTION.essay](REFLECTION.essay) | `+3 / -3` (Submitted) | Populated `answer` fields for `q1`, `q2`, and `q3` |
| [_verify_tmp.py](_verify_tmp.py) | `+384` (Added) | Temporary 18-case edge-case verification harness (precedence, Turkish `İ`/`ı`, `PAID` fallthrough, `400`/`409` batch rollback, snapshots, concurrency) |

---

## Verification & Session Log

1. `python -m pytest -q` — `6 passed` (visible suite).
2. `python3 -m unittest -v test_client.py` — `6/6` tests passed.
3. `python3 -B _verify_tmp.py` — all 18 edge-case checks passed.
4. `bash .theia/run_tests.sh` — final workspace validation passed.
5. **Authoritative grading suite** — **40 / 40 passed**.

---

## Next Steps (To Target 100 / 100)

1. **Design Reasoning (Q1):** Contrast in-process `threading.Lock` vs. multi-node coordination, explain transient `40001`/deadlock retry handling, and discuss row-lock contention across large batches.
2. **Design Reasoning (Q2 & Q3):** Explicitly analyze tombstone storage vs. audit retention trade-offs (Q2) and index write-amplification vs. read latency plus the need for transaction isolation alongside indexes (Q3).
