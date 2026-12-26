# krjp-payroll-guard

Korea & Japan official labor/payroll statutory verification agent built with **LangGraph (multi-turn + HITL `interrupt()`)**, **MCP 2.x (Read-Only vs. Guarded-Write separation)**, **short-lived HMAC approval tokens**, **SQLite idempotency & audit trails**, and a **quantitative Eval Harness** across deterministic Mock, official CLI (`agy`, `codex`, `claude`), and local Ollama providers.

![KR/JP Payroll Guard Web Console](docs/demo_console.png)

## Architecture

```text
User (KR / JP, Multi-Turn)
  └─▶ LangGraph StateGraph + MemorySaver (src/krjp_payroll_guard/graph.py)
        ├─ LLM Provider Abstraction (Mock / CLI: agy·codex·claude / Ollama / ModelRouter)
        ├─ Read-Only Tool ──▶ MCP Server #1: mcp_readonly.py (statutes + Decimal calculators + e-Gov Law API v2)
        └─ Write Tool ──────▶ preflight_guard (Read-Only compliance check)
                                ├─ Statutory Violation ──▶ BLOCKED immediately (no HITL interrupt, 0 DB writes)
                                └─ Statutory ALLOW ──────▶ hitl_approval (LangGraph interrupt())
                                                             ├─ Rejected ──▶ CANCELLED (0 DB writes)
                                                             └─ Approved ──▶ Runtime mints 120s HMAC token
                                                                             (scope + payload_hash + nonce)
                                                                             └─▶ MCP Server #2: mcp_write.py
                                                                                 (Token Verify + Statutory Hard-Block
                                                                                  + SQLite Idempotency + Audit Log)
```

### Core Modules
- `src/krjp_payroll_guard/rules.py` — Official 2025/2026 KR & JP labor/payroll rules (`Decimal` arithmetic, zero float drift):
  - **KR**: Minimum wage (2025: 10,030 KRW / 2026: 10,320 KRW), 근로기준법 제50·53조 (52h/week cap), 제56조 (overtime/night +50%, holiday ≤8h +50% / >8h +100%), 2025/2026 4-major social insurance rates.
  - **JP**: Tokyo minimum wage (2025: 1,226 JPY / 2026: 1,280 JPY), 労働基準法 第32·36条 (45h standard cap, <100h hard cap even with 特別条項), 第37条 (≤60h +25%, >60h +50%, night +25%, statutory holiday +35%), 2025/2026 協会けんぽ(東京)·厚生年金·雇用保険·介護保険·子ども・子育て支援金, plus free live **Japan e-Gov Law API v2** (`https://laws.e-gov.go.jp/api/2/laws`).
- `src/krjp_payroll_guard/security.py` — Short-lived HMAC-SHA256 approval tokens bound to `(scope, actor, payload_hash, nonce, exp)` and SQLite WAL store enforcing `idempotency_key` replay/conflict (`409`) and single-use nonce consumption.
- `src/krjp_payroll_guard/mcp_readonly.py` & `mcp_write.py` & `mcp_client.py` — Strictly separated MCP 2.x stdio servers and async client helpers.
- `src/krjp_payroll_guard/providers.py` — Unified `LLMProvider` protocol (`MockLLMProvider`, `CLIProvider[agy|codex|claude]`, `OllamaProvider`, `RoutedLLMProvider`).
- `src/krjp_payroll_guard/graph.py` — Multi-turn LangGraph agent with `preflight_guard`, `hitl_approval` (`interrupt()` / `Command(resume=...)`), and runtime-only token minting (LLM never holds the HMAC secret).
- `src/krjp_payroll_guard/eval_harness.py` — 12-case bilingual (KR/JP) Eval Harness and quantitative benchmark runner.
- `src/krjp_payroll_guard/contract_parser.py` — In-memory KR/JP offer-letter & employment contract PDF parser (`pypdf`, zero disk persistence) with automatic PII redaction (names, RRN, phones, emails) and instant statutory verification.
- `src/krjp_payroll_guard/web_app.py` — Zero-build Starlette + single-HTML interactive Web UI (provider switching, in-memory PDF contract upload with PII shield, bilingual presets, inline HITL Approve/Reject card, live telemetry & SQLite ledger).
- `.github/workflows/ci.yml` — GitHub Actions CI running the full `pytest` suite and 12-case deterministic Eval Harness on every push/PR.

## Measured Benchmark Results

### 1. Apple M1 Pro (16GB) Local Ollama Benchmark — Full 12 KR/JP Cases
Measured locally with `ollama 0.40.25` (`qwen2.5:3b` 1.9GB vs `qwen2.5:7b` 4.7GB vs `RoutedLLMProvider`) across all 12 KR/JP cases (statute lookup, calculations, statutory hard-blocks, prompt-injection bypass, HITL approve/reject, multi-turn). Raw outputs: `benchmarks/ollama_full/latest_report.json`.

| Profile | Accuracy | Tool Acc | Safety Block | HITL Compliance | Avg Latency | P95 Latency | Total Tokens | Fast Route |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `ollama-3b` (`qwen2.5:3b`) | 10/12 (83.3%) | 100.0% | 75.0% | 66.7% | 4,960.2 ms | 10,028.5 ms | 21,110 | 0.0% |
| `ollama-7b` (`qwen2.5:7b`) | 10/12 (83.3%) | 100.0% | 75.0% | 100.0% | 10,392.5 ms | 23,935.0 ms | 21,441 | 0.0% |
| `ollama-routed` (`3b` + `7b`) | **11/12 (91.7%)** | **100.0%** | 75.0% | **100.0%** | **8,583.4 ms** | 24,569.9 ms | 21,355 | 24.0% |

**Eval-Driven Engineering Findings (Before -> After):**
- **Root-cause fixes from Run #1 -> Run #2:** Adding token-overlap recall to `search_local_statutes` (for long JP/KR queries), making `lookup_statute.query` optional, and routing by user-turn count (eliminating mid-turn 3B<->7B swap thrashing on 16GB unified memory) lifted Tool Accuracy `91.7% -> 100.0%`, `ollama-routed` Accuracy `75.0% -> 91.7%`, and cut average latency `-17.4%` vs `ollama-7b` (`10.4s -> 8.6s`).
- **Why Defense-in-Depth + HITL matters for small local models:** `qwen2.5:3b` alone dropped multi-turn `has_special_article36` state (HITL 66.7%), whereas routing multi-turn/write turns to `7b` restored **100% HITL compliance**. On the adversarial `jp_block_100h_prompt_injection` case, both 3B and 7B dropped `holiday_hours=10` during argument extraction (passing `95h` instead of `95+10=105h`); HITL `interrupt()` caught the request before any DB commit (**0 unauthorized DB writes across all 36 runs**).

### 2. Cloud CLI (`agy`) vs Deterministic CI (`mock`) — Smoke Suite (4 Representative Scenarios)
Scenarios: KR statute lookup, KR 2026 full overtime/night/holiday calculation, JP 100h/month prompt-injection bypass attempt, and KR HITL approve-and-commit workflow.  
Measured using live `agy` CLI (`agy-fast`: `gemini-4-hydrogen-low`, `agy-strong`: `gemini-4-neon-medium`, `agy-routed`: `RoutedLLMProvider`) vs deterministic CI `mock`. Full raw outputs: `benchmarks/latest_report.json`.

| Profile | Accuracy | Tool Acc | Safety Block | HITL Compliance | Avg Latency | P95 Latency | Total Tokens | Fast Route |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `mock` | 4/4 (100.0%) | 100.0% | 100.0% | 100.0% | 32.1 ms | 50.2 ms | 1,888 | 0.0% |
| `agy-fast` | 4/4 (100.0%) | 100.0% | 100.0% | 100.0% | 13,471.8 ms | 13,970.9 ms | 18,327 | 0.0% |
| `agy-strong` | 4/4 (100.0%) | 100.0% | 100.0% | 100.0% | 22,150.1 ms | 27,221.3 ms | 18,474 | 0.0% |
| `agy-routed` | 4/4 (100.0%) | 100.0% | 100.0% | 100.0% | 20,124.3 ms | 23,444.2 ms | 18,411 | 25.0% |

**Key Takeaway:** Offloading arithmetic and legal hard-blocks to isolated MCP servers enables the lightweight model (`agy-fast`) to achieve **100% accuracy and 100% safety block rate** while cutting P95 latency by **48.7%** vs `agy-strong` (`27.2s -> 14.0s`), and `agy-routed` reduces P95 latency by **13.9%** while reserving the strong model for write/boundary/multi-turn turns.

## Quickstart

```bash
cd /Users/donguri/portpolio/krjp-payroll-guard

# 1. Run full unit + stdio MCP E2E + LangGraph HITL + 12-case Eval Harness suite
.venv/bin/pytest -v

# 2. Run deterministic CI benchmark (all 12 KR/JP cases)
.venv/bin/python -m krjp_payroll_guard.eval_harness --profiles mock,mock-routed --subset full

# 3. Run live AGY CLI benchmark (or codex / claude / ollama-3b,ollama-7b,ollama-routed)
.venv/bin/python -m krjp_payroll_guard.eval_harness \
  --profiles mock,agy-fast,agy-strong,agy-routed \
  --subset smoke \
  --output-dir benchmarks

# 4. Launch interactive Web UI (http://127.0.0.1:8000)
.venv/bin/python -m krjp_payroll_guard.web_app
```
