# Payment Reconciliation (`payment-reconcile-api`) — Project Result

- **Platform**: LeetCode Project Beta (`https://leetcode.com/project/?detail=payment-reconcile-api`)
- **Report**: [report](https://leetcode.com/project/payment-reconcile-api/report/ekxjt5/)
- **Language / Runtime**: Python 3.11
- **Submitted**: Nov 30, 2026 17:35
- **Time Spent**: 35m 16s
- **Agent Exchanges**: 6
- **Final Score**: **95 / 100 pts**

> **Summary**: All authoritative tests pass (`40/40`), and the service covers strict parsing, tiered matching, idempotent replay, and serializable batches. The strongest point is the staged `_commit_staged` path under one lock, which keeps ledger and cache rollback together. The main area left to improve is making retry and trade-off reasoning explicit in the design reasoning answers.

---

## Score Breakdown

| Category | Score | Notes |
| --- | --- | --- |
| **Code behavior** | **50 / 50** | 40 of 40 authoritative grading checks passed (`0` failed) |
| **Code quality** | **19 / 20** | Clean separation of `_parse_positive_cents`, `_parse_due_date`, `_parse_invoice_row`, `_find_match`, and `_commit_staged` under `_lock` |
| **Judgment & direction** | **8.5 / 10** | Clear contract & scope (`service.py`-only edits, targeted edge-case checks); agent made the final two code adjustments |
| **First-hand verification** | **9.3 / 10** | Ran custom 18-case edge-case harness (`_verify_tmp.py`), `unittest` (`test_client.py`), and `.theia/run_tests.sh` |
| **Design reasoning** | **8.5 / 10** | Q1: `82/100`, Q2: `90/100`, Q3: `85/100` |

---

## Problem Summary (`QUESTION.md` / `OVERVIEW.md`)

**ReconcileHub** matches incoming payments to open invoices behind a fixed HTTP adapter (`server.py`, `app.py`, `models.py`):

- Register invoice batches atomically (`POST /invoices`).
- Match each payment against `"UNPAID"` invoices in descending priority:
  1. **Tier 1 (`id`)**: Case-insensitive `paying for:` / `paying off:` memo markers (including Turkish `i`/`I`/`İ`/`ı` handling while keeping invoice IDs case-sensitive).
  2. **Tier 2 (`exact`)**: Exact cent match.
  3. **Tier 3 (`fuzzy`)**: Inclusive tolerance `[amount - forgiveness, amount + forgiveness]` when `forgiveness > 0`.
- Break ties deterministically by `(due_date, abs(invoice_amount - payment_amount), invoice_id)`.
- Enforce per-key idempotency (`200` replay with detached payload copy, `409 idempotency_conflict` on payload mismatch).
- Execute payment batches transactionally (`POST /payment-batches`) with full ledger and cache rollback on error.
- Guarantee thread safety and snapshot isolation across all public methods.

---

## Implemented Files & Changes

| File | Change | Purpose |
| --- | --- | --- |
| [service.py](file:///e:/Payment%20Reconciliation/service.py) | `+288 / -7` | Full thread-safe `ReconciliationService` implementation with strict ASCII/date parsing, `_TIER1_MARKER_RE`, `_find_match`, `_evaluate_payment`, and atomic `_commit_staged` |
| `REFLECTION.essay` (submitted on LeetCode) | `+3 / -3` | Populated `answer` fields for `q1`, `q2`, and `q3` |
| [_verify_tmp.py](file:///e:/Payment%20Reconciliation/_verify_tmp.py) | `+384` | Temporary verification harness covering 18 edge-case checks (precedence, Turkish `İ`/`ı`, `PAID` fallthrough, `400`/`409` batch rollback, snapshots, concurrency) |

---

## Verification History

1. `python -m pytest -q` — `6 passed` (visible suite).
2. `python3 -m unittest -v test_client.py` — `6/6` tests passed.
3. `python3 -B _verify_tmp.py` — all 18 edge-case checks passed.
4. `bash .theia/run_tests.sh` — final workspace validation passed.
5. **Authoritative grading suite** — **40 / 40 passed**.

---

## Design Reasoning Review (`REFLECTION.essay`)

### Q1 — Multi-server batch & idempotency atomicity (`82 / 100`)
- **Question**: *When scaling this service across multiple servers, how would you make an entire payment batch and its idempotency entries atomic?*
- **Submitted Answer**:
  > To make an entire payment batch and its idempotency entries atomic across multiple servers, store both the invoice ledger and the idempotency records in the same ACID relational database and execute the whole batch inside a single database transaction. At the start of each payment row with a key, insert or lock the idempotency record using a unique key constraint and verify that its stored canonical payload matches the incoming request, aborting and rolling back the entire transaction with a conflict error if the payload differs. During matching, lock candidate unpaid invoice rows with row-level locks such as `SELECT FOR UPDATE` or apply an atomic conditional update on `status = 'UNPAID'` so concurrent servers cannot settle the same invoice twice. Because every invoice update and every idempotency insert share one transaction boundary, any validation failure, idempotency conflict, or serialization error rolls back all settlements and keys from that batch together while keeping prior committed state untouched.
- **Grader Feedback**: Covered shared ACID transaction, unique key constraint, row locks/conditional updates, rollback, and serialization errors.
- **What to Add Next Time**: Explicitly explain why an in-process mutex (`threading.Lock`) cannot coordinate across separate server instances, how callers/workers safely retry transient serialization failures (`40001` / deadlocks), and the throughput vs. lock-contention trade-off of holding row locks across multi-row batches.

### Q2 — Safe idempotency expiration (`90 / 100`)
- **Question**: *How would you expire idempotency records without silently settling a late retry again?*
- **Submitted Answer**:
  > To expire idempotency records without silently settling a late retry again, separate short-lived response body caching from long-lived replay protection by pruning only the cached JSON payload after a TTL while retaining a lightweight tombstone record containing the key, payload hash, and outcome. If old keys must eventually be removed completely to bound storage, enforce a request retention window or timestamp watermark so any request arriving with an expired or unrecognized key outside the valid window is rejected explicitly with an error rather than falling through to match an open invoice. Additionally, storing the idempotency key or payment identifier on the durable settlement record lets the service detect late retries against already-settled transactions before evaluating the open ledger.
- **Grader Feedback**: Covered TTL pruning of cached bodies, durable tombstones or timestamp watermarks, explicit rejection of expired keys, and why plain deletion is unsafe.
- **What to Add Next Time**: State the explicit storage cost vs. audit/compliance retention trade-off when deciding between keeping lightweight tombstones indefinitely vs. hard-purging keys behind a cutoff watermark.

### Q3 — Indexing & deterministic tie-breaking under concurrency (`85 / 100`)
- **Question**: *How would you index invoice matching while keeping tie-breaking deterministic under concurrent payments?*
- **Submitted Answer**:
  > To index invoice matching while keeping tie-breaking deterministic under concurrent payments, maintain partial indexes restricted to unpaid invoices: a hash or primary index on `invoice_id` for constant-time Tier 1 lookups, and composite sorted indexes on `(amount_cents, due_date, invoice_id)` and `(due_date, invoice_id)` for Tier 2 and Tier 3 range queries. For exact matches, querying the composite amount index returns the candidate with the earliest `due_date` and smallest `invoice_id` directly, while for fuzzy matches within `[amount - forgiveness, amount + forgiveness]`, scanning unpaid invoices in `(due_date, invoice_id)` order allows stopping as soon as the earliest `due_date` containing a valid candidate has been evaluated for minimum amount difference. Under concurrent payments, serialize or block on row-level locks rather than skipping locked rows so competing transactions wait for the winner to commit or roll back instead of picking a secondary tie-breaker out of order.
- **Grader Feedback**: Covered partial unpaid indexes by ID and `(amount_cents, due_date, invoice_id)`, range filtering for fuzzy matches, deterministic ordering, and blocking row locks for concurrent winners.
- **What to Add Next Time**: Explicitly note the write-amplification vs. read/query-latency trade-off of maintaining multiple partial composite indexes on updates (`UNPAID` → `PAID`), and state clearly that indexes only accelerate candidate lookup—they do not replace transaction isolation or row locking for conflict control.
