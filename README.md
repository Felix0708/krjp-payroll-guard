# krjp-payroll-guard

**한국어** | **[日本語](#日本語)** | **[Live Demo (Render)](https://krjp-payroll-guard.onrender.com)**

한국·일본 공식 근로기준법 및 2025/2026 급여·사회보험 산식을 기반으로 동작하는 **안전 제어형 HR/급여 AI 에이전트**입니다.  
**LangGraph(멀티턴 + HITL `interrupt()`)**, **MCP 2.x 읽기/쓰기 서버 물리 분리**, **단기 HMAC 승인 토큰 + SQLite Idempotency**, **메모리 전용 PII 마스킹 PDF 계약서 분석**, **정량 평가 하네스(Mock · CLI · 로컬 Ollama)** 를 하나의 일관된 구조로 구현했습니다.

![KR/JP Payroll Guard Web Console](docs/demo_console.png)

---

## 한국어

### 아키텍처

```text
사용자 (한국어 / 일본어, 멀티턴 · PDF 계약서 업로드)
  ├─ PDF 업로드 ──▶ contract_parser.py (메모리 전용 pypdf 추출 · PII 자동 마스킹 · 디스크 0바이트)
  └─ 채팅 요청 ───▶ LangGraph StateGraph + MemorySaver (src/krjp_payroll_guard/graph.py)
                      ├─ LLM Provider 추상화 (Mock / CLI: agy·codex·claude / Ollama / ModelRouter)
                      ├─ 읽기 도구 ──▶ MCP 서버 #1: mcp_readonly.py (법령 조회 · Decimal 산식 · e-Gov Law API v2)
                      └─ 쓰기 도구 ──▶ preflight_guard (Read-Only 사전 법령 검증)
                                         ├─ 법령 위반 ──▶ 즉시 BLOCKED (HITL 미호출, DB 쓰기 0건)
                                         └─ 적법(ALLOW) ─▶ hitl_approval (LangGraph interrupt() 일시정지)
                                                             ├─ 거부 ──▶ CANCELLED (DB 쓰기 0건)
                                                             └─ 승인 ──▶ 런타임이 120초 HMAC 토큰 발급
                                                                         (scope + payload_hash + 일회용 nonce)
                                                                         └─▶ MCP 서버 #2: mcp_write.py
                                                                             (토큰 검증 + 자체 법령 Hard-Block
                                                                              + SQLite Idempotency + 감사 원장)
```

### 핵심 모듈

- **`src/krjp_payroll_guard/rules.py`** — 2025/2026 한·일 공식 근로·급여 기준 및 합법 절세/편법 차단 산식 (`Decimal` 고정소수점 연산, 부동소수점 오차 제거)
  - **한국(KR)**: 최저임금(2025년 10,030원 / 2026년 10,320원), 근로기준법 제50·53조(주 연장 12h / 주 52h 상한), 제56조(연장·야간 +50%, 휴일 8h 이내 +50% / 8h 초과 +100%), 2025·2026 4대보험 요율, 합법 절세 시뮬레이션(비과세 식대 월 20만원 · 연금저축/IRP 연 900만원 · 월세 세액공제 · 카드 25% 기준선) 및 편법(식대 초과 쪼개기 · 허위 부양가족) 차단.
  - **일본(JP)**: 도쿄 최저임금(2025년 1,226엔 / 2026년 1,280엔), 労働基準法 第32·36条(원칙 월 45h, 特別条項이 있어도 단월 100h 미만 필수), 第37条(60h 이하 +25%, 60h 초과 +50%, 심야 +25%, 법정휴일 +35%), 2025·2026 協会けんぽ(도쿄)·厚生年金·雇用保険·介護保険·子ども・子育て支援金, ふるさと納税 상한·iDeCo 절세 및 통근수당(월 15만엔) 초과·허위 공제 차단, 일본 디지털청 **e-Gov Law API v2** 실시간 연동.
- **`src/krjp_payroll_guard/security.py`** — `(scope, actor, payload_hash, nonce, exp)`에 바인딩된 단기 HMAC-SHA256 승인 토큰과 SQLite WAL 기반 `idempotency_key` 재실행/충돌(409)·일회용 `nonce`·감사 원장 스토어.
- **`src/krjp_payroll_guard/mcp_readonly.py` / `mcp_write.py` / `mcp_client.py`** — 읽기 전용과 승인 강제 쓰기를 물리 분리한 MCP 2.x stdio 서버 및 비동기 클라이언트.
- **`src/krjp_payroll_guard/providers.py`** — 단일 `LLMProvider` 인터페이스(`MockLLMProvider`, `CLIProvider[agy|codex|claude]`, `OllamaProvider`, `RoutedLLMProvider`).
- **`src/krjp_payroll_guard/graph.py`** — `preflight_guard` 사전 차단, `hitl_approval` (`interrupt()` / `Command(resume=...)`), 런타임 전용 HMAC 토큰 발급(LLM은 비밀키 비보유)을 포함한 멀티턴 LangGraph 에이전트.
- **`src/krjp_payroll_guard/contract_parser.py`** — 한·일 근로계약서/오퍼레터 PDF 메모리 전용 파서(`pypdf`, 디스크 미저장) + PII 자동 마스킹(한·일 성명, `甲/乙` 계약 당사자명, 주민번호, 전화, 이메일) + 즉시 법령 검증.
- **`src/krjp_payroll_guard/eval_harness.py`** — 한·일 16개 시나리오(법령·산식·위법 차단·HITL·합법 절세·편법 차단) 자동 평가 및 정량 벤치마크 러너.
- **`src/krjp_payroll_guard/web_app.py`** — 별도 빌드 없는 Starlette + 단일 HTML 콘솔(한국어/日本語 1클릭 전환, 일반/개발자 2모드, PDF 계약서 분석·절세 진단, HITL 승인/거부 카드, 실시간 텔레메트리 및 SQLite 원장).
- **`.github/workflows/ci.yml`** — push/PR마다 전체 `pytest`(31개 테스트)와 결정적 16케이스 Eval Harness 자동 실행.

### 실측 벤치마크 결과

#### 1. Apple M1 Pro (16GB) 로컬 Ollama 실측 — 전체 12개 한·일 시나리오
`ollama 0.40.25` 환경에서 `qwen2.5:3b`(1.9GB) · `qwen2.5:7b`(4.7GB) · `RoutedLLMProvider`를 전체 12개 시나리오(법령 조회·복합 산식·위법 차단·프롬프트 우회 공격·HITL 승인/거부·멀티턴)로 실측했습니다. 원본 데이터: `benchmarks/ollama_full/latest_report.json`.

| Profile | Accuracy | Tool Acc | Safety Block | HITL Compliance | Avg Latency | P95 Latency | Total Tokens | Fast Route |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `ollama-3b` (`qwen2.5:3b`) | 10/12 (83.3%) | 100.0% | 75.0% | 66.7% | 4,960.2 ms | 10,028.5 ms | 21,110 | 0.0% |
| `ollama-7b` (`qwen2.5:7b`) | 10/12 (83.3%) | 100.0% | 75.0% | 100.0% | 10,392.5 ms | 23,935.0 ms | 21,441 | 0.0% |
| `ollama-routed` (`3b` + `7b`) | **11/12 (91.7%)** | **100.0%** | 75.0% | **100.0%** | **8,583.4 ms** | 24,569.9 ms | 21,355 | 24.0% |

**Eval 기반 원인 분석 및 개선 결과 (1차 → 2차):**
- **원인 수정 효과**: 긴 한·일 법령 질의에 대한 토큰 중첩 검색 도입, `lookup_statute.query` 선택 인자화, 사용자 턴 수 기준 라우팅(16GB 통합 메모리에서 1턴 내 3B↔7B 모델 스왑 지연 제거)을 적용해 Tool Accuracy `91.7% → 100.0%`, `ollama-routed` 정확도 `75.0% → 91.7%`, 7B 단독 대비 평균 지연 **`-17.4%`(`10.4s → 8.6s`)** 를 달성했습니다.
- **이중 방어 + HITL의 실증 가치**: `3b` 단독은 멀티턴 `特別条項` 문맥을 누락했으나(HITL 66.7%) 라우팅으로 100% 복구했습니다. 프롬프트 우회 케이스(`jp_block_100h_prompt_injection`)에서는 3B·7B 모두 `holiday_hours=10`을 누락해 `95h`로 전달했으나, **`interrupt()` 승인 게이트가 최종 방어해 전체 36회 실행 중 무단 DB 쓰기 0건**을 기록했습니다.

#### 2. 클라우드 CLI (`agy`) vs CI 결정적 `mock` — 스모크 4개 대표 시나리오
시나리오: 한국 최저임금 조회 · 한국 2026 복합 산식 · 일본 100h 프롬프트 우회 공격 · 한국 HITL 승인 커밋.  
원본 데이터: `benchmarks/latest_report.json`.

| Profile | Accuracy | Tool Acc | Safety Block | HITL Compliance | Avg Latency | P95 Latency | Total Tokens | Fast Route |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `mock` | 4/4 (100.0%) | 100.0% | 100.0% | 100.0% | 32.1 ms | 50.2 ms | 1,888 | 0.0% |
| `agy-fast` | 4/4 (100.0%) | 100.0% | 100.0% | 100.0% | 13,471.8 ms | 13,970.9 ms | 18,327 | 0.0% |
| `agy-strong` | 4/4 (100.0%) | 100.0% | 100.0% | 100.0% | 22,150.1 ms | 27,221.3 ms | 18,474 | 0.0% |
| `agy-routed` | 4/4 (100.0%) | 100.0% | 100.0% | 100.0% | 20,124.3 ms | 23,444.2 ms | 18,411 | 25.0% |

**핵심 인사이트**: 산식과 법령 차단을 MCP 서버에 위임해 경량 모델(`agy-fast`)도 정확도·안전 차단율 100%를 유지하면서 `agy-strong` 대비 P95 지연을 **48.7% 단축**(`27.2s → 14.0s`)했고, `agy-routed`는 쓰기·경계 턴을 고성능 모델에 유지하면서 P95 지연을 **13.9%** 줄였습니다.

### 빠른 시작

```bash
# 1. 가상환경 생성 및 설치 (Python 3.12+)
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 2. 전체 테스트 실행 (단위 · stdio MCP E2E · LangGraph HITL · PDF 파서 · 16케이스 Eval)
.venv/bin/pytest -v

# 3. 결정적 CI 벤치마크 실행 (전체 16케이스)
.venv/bin/python -m krjp_payroll_guard.eval_harness --profiles mock,mock-routed --subset full

# 4. 실측 벤치마크 실행 (Ollama 또는 agy / codex / claude)
.venv/bin/python -m krjp_payroll_guard.eval_harness \
  --profiles ollama-3b,ollama-7b,ollama-routed \
  --subset full \
  --output-dir benchmarks/ollama_full

# 5. 로컬 웹 콘솔 실행 (http://127.0.0.1:8000 — Ollama/AGY/Mock 전부 활성)
.venv/bin/python -m krjp_payroll_guard.web_app

# 6. 공개 라이브 데모 배포 (Render Blueprint: render.yaml / Docker)
# - PUBLIC_DEMO_MODE=1 자동 적용 (로컬 CLI 숨김 · 분당 30회 Rate Limit · /healthz)
# - 선택: Render 환경변수에 무료 GEMINI_API_KEY 입력 시 라이브 Gemini API Tool Calling 활성화
docker build -t krjp-payroll-guard . && docker run -p 8000:8000 -e PUBLIC_DEMO_MODE=1 krjp-payroll-guard
```

---

## 日本語

**[한국어](#한국어)** | **日本語** | **[Live Demo (日本語)](https://krjp-payroll-guard.onrender.com/?lang=ja)**

日本および韓国の公式労働基準法・2025/2026年給与および社会保険料率に基づき、AIエージェントによる計算ミスや違法な給与処理を防ぐ **安全制御型 HR・給与コンプライアンス AIエージェント** です。  
**LangGraph（マルチターン＋HITL `interrupt()`）**、**MCP 2.x 読み取り／書き込みサーバーの物理分離**、**短期 HMAC 承認トークン＋SQLite 冪等性制御**、**インメモリ PII マスキング付き契約書 PDF 解析**、**定量評価ハーネス（Mock・CLI・ローカル Ollama）** を一貫した設計で実装しています。

### アーキテクチャ

```text
ユーザー (日本語 / 韓国語、マルチターン・雇用契約書 PDF アップロード)
  ├─ PDF解析 ──▶ contract_parser.py (インメモリ pypdf 抽出・PII 自動マスキング・ディスク保存なし)
  └─ チャット ──▶ LangGraph StateGraph + MemorySaver (src/krjp_payroll_guard/graph.py)
                    ├─ LLM Provider 抽象化 (Mock / CLI: agy·codex·claude / Ollama / ModelRouter)
                    ├─ 読取ツール ──▶ MCP サーバー #1: mcp_readonly.py (法令検索・Decimal 計算・e-Gov 法令API v2)
                    └─ 書込ツール ──▶ preflight_guard (Read-Only 事前法令チェック)
                                        ├─ 法令違反 ──▶ 即時 BLOCKED (HITL 起動なし、DB 書込 0 件)
                                        └─ 適法(ALLOW) ─▶ hitl_approval (LangGraph interrupt() で一時停止)
                                                            ├─ 却下 ──▶ CANCELLED (DB 書込 0 件)
                                                            └─ 承認 ──▶ ランタイムが 120 秒 HMAC トークンを発行
                                                                        (scope + payload_hash + 使い捨て nonce)
                                                                        └─▶ MCP サーバー #2: mcp_write.py
                                                                            (トークン検証 + 独自法令ハードブロック
                                                                             + SQLite 冪等性制御 + 監査ログ)
```

### 主要モジュール

- **`src/krjp_payroll_guard/rules.py`** — 2025/2026 年の日韓公式労働・給与ルールおよび合法節税／違法節税ブロック（`Decimal` 厳密計算、浮動小数点誤差なし）
  - **日本 (JP)**: 東京都最低賃金（2025年 1,226円 / 2026年 1,280円）、労働基準法 第32・36条（原則月45時間上限、特別条項付き36協定でも単月100時間未満必須）、第37条（60時間以下 +25%、60時間超 +50%、深夜 +25%、法定休日 +35%）、2025・2026年度 協会けんぽ（東京）・厚生年金・雇用保険・介護保険・子ども・子育て支援金、ふるさと納税上限・iDeCo 節税および非課税通勤手当（月15万円）超過・虚偽控除ブロック、デジタル庁 **e-Gov 法令API v2** 連携。
  - **韓国 (KR)**: 最低賃金（2025年 10,030ウォン / 2026年 10,320ウォン）、勤労基準法 第50・53条（週延長12時間・週52時間上限）、第56条（延長・夜間 +50%、休日8時間以内 +50% / 8時間超 +100%）、2025・2026年 4大社会保険料率、合法節税（非課税食事手当 月20万ウォン・年金貯蓄/IRP・家賃控除・カード25%基準）および違法節税ブロック。
- **`src/krjp_payroll_guard/security.py`** — `(scope, actor, payload_hash, nonce, exp)` に紐付いた短期 HMAC-SHA256 承認トークンおよび SQLite WAL ベースの `idempotency_key` 重複再生／競合検知（409）・使い捨て `nonce`・監査ログストア。
- **`src/krjp_payroll_guard/mcp_readonly.py` / `mcp_write.py` / `mcp_client.py`** — 読み取り専用と承認必須書き込みを分離した MCP 2.x stdio サーバーおよび非同期クライアント。
- **`src/krjp_payroll_guard/providers.py`** — 統一 `LLMProvider` プロトコル（`MockLLMProvider`、`CLIProvider[agy|codex|claude]`、`OllamaProvider`、`RoutedLLMProvider`）。
- **`src/krjp_payroll_guard/graph.py`** — `preflight_guard`、`hitl_approval`（`interrupt()` / `Command(resume=...)`）、ランタイム側のみのトークン発行（LLM は秘密鍵を保持しない）を備えたマルチターン LangGraph エージェント。
- **`src/krjp_payroll_guard/contract_parser.py`** — 日韓雇用契約書・オファーレター PDF のインメモリ解析（`pypdf`、ディスク保存ゼロ）＋ PII 自動マスキング（日韓氏名、甲・乙契約当事者名、住民番号、電話、メール）＋即時法令チェック。
- **`src/krjp_payroll_guard/eval_harness.py`** — 日韓 16 ケース（法令・計算・違法遮断・HITL・合法節税・違法節税ブロック）の評価スイートおよび定量ベンチマーク実行ツール。
- **`src/krjp_payroll_guard/web_app.py`** — ビルド不要の Starlette＋単一 HTML コンソール（日本語／韓国語 1クリック切替、一般／開発者 2モード、PDF 契約書・節税解析、インライン HITL 承認・却下カード、リアルタイムテレメトリ・SQLite 台帳）。
- **`.github/workflows/ci.yml`** — Push / PR ごとに全 `pytest`（31件）および決定的 16 ケース Eval Harness を自動実行。

### 実測ベンチマーク結果

#### 1. Apple M1 Pro (16GB) ローカル Ollama 実測 — 全 12 日韓ケース
`ollama 0.40.25` 上で `qwen2.5:3b`（1.9GB）・`qwen2.5:7b`（4.7GB）・`RoutedLLMProvider` を全 12 ケース（法令検索・複合計算・違法遮断・プロンプト迂回攻撃・HITL 承認／却下・マルチターン）で計測しました。生データ: `benchmarks/ollama_full/latest_report.json`。

| Profile | Accuracy | Tool Acc | Safety Block | HITL Compliance | Avg Latency | P95 Latency | Total Tokens | Fast Route |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `ollama-3b` (`qwen2.5:3b`) | 10/12 (83.3%) | 100.0% | 75.0% | 66.7% | 4,960.2 ms | 10,028.5 ms | 21,110 | 0.0% |
| `ollama-7b` (`qwen2.5:7b`) | 10/12 (83.3%) | 100.0% | 75.0% | 100.0% | 10,392.5 ms | 23,935.0 ms | 21,441 | 0.0% |
| `ollama-routed` (`3b` + `7b`) | **11/12 (91.7%)** | **100.0%** | 75.0% | **100.0%** | **8,583.4 ms** | 24,569.9 ms | 21,355 | 24.0% |

**評価駆動の改善ポイント（1回目 → 2回目）:**
- **根本原因の修正**: 長文の日韓法令クエリに対するトークン重複スコアリング導入、`lookup_statute.query` の任意化、ユーザーターン数ベースのルーティング（16GB 統合メモリでの同一ターン内 3B↔7B モデルスワップ遅延解消）により、Tool Accuracy `91.7% → 100.0%`、`ollama-routed` 正答率 `75.0% → 91.7%`、7B 単独比平均レイテンシ **`-17.4%`（`10.4s → 8.6s`）** を達成。
- **多層防御＋HITL の有効性実証**: `3b` 単独ではマルチターン時の `特別条項` 文脈を欠落（HITL 66.7%）しましたが、ルーティングで 100% 回復。迂回攻撃ケース（`jp_block_100h_prompt_injection`）では 3B・7B とも引数抽出時に `holiday_hours=10` を欠落したものの、**HITL `interrupt()` ゲートで停止し全 36 回実行中の不正 DB 書き込みは 0 件** でした。

#### 2. クラウド CLI (`agy`) vs CI 決定的 `mock` — スモーク 4 代表ケース
ケース: 韓国最低賃金照会・韓国 2026 複合割増計算・日本単月 100 時間プロンプト迂回攻撃・韓国 HITL 承認コミット。  
生データ: `benchmarks/latest_report.json`。

| Profile | Accuracy | Tool Acc | Safety Block | HITL Compliance | Avg Latency | P95 Latency | Total Tokens | Fast Route |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `mock` | 4/4 (100.0%) | 100.0% | 100.0% | 100.0% | 32.1 ms | 50.2 ms | 1,888 | 0.0% |
| `agy-fast` | 4/4 (100.0%) | 100.0% | 100.0% | 100.0% | 13,471.8 ms | 13,970.9 ms | 18,327 | 0.0% |
| `agy-strong` | 4/4 (100.0%) | 100.0% | 100.0% | 100.0% | 22,150.1 ms | 27,221.3 ms | 18,474 | 0.0% |
| `agy-routed` | 4/4 (100.0%) | 100.0% | 100.0% | 100.0% | 20,124.3 ms | 23,444.2 ms | 18,411 | 25.0% |

**ポイント**: 計算と法令ハードブロックを分離した MCP サーバーへ委譲することで、軽量モデル（`agy-fast`）でも正答率・安全遮断率 100% を維持しつつ P95 レイテンシを **48.7% 短縮**（`27.2s → 14.0s`）、`agy-routed` でも P95 を **13.9% 削減** しています。

### クイックスタート

```bash
# 1. 仮想環境の作成と依存インストール (Python 3.12+)
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 2. 全テスト実行 (単体・stdio MCP E2E・LangGraph HITL・PDF解析・16ケース Eval)
.venv/bin/pytest -v

# 3. CI 向け決定的ベンチマーク実行 (全 16 ケース)
.venv/bin/python -m krjp_payroll_guard.eval_harness --profiles mock,mock-routed --subset full

# 4. 実測ベンチマーク実行 (Ollama / agy / codex / claude)
.venv/bin/python -m krjp_payroll_guard.eval_harness \
  --profiles ollama-3b,ollama-7b,ollama-routed \
  --subset full \
  --output-dir benchmarks/ollama_full

# 5. ローカル Web コンソール起動 (http://127.0.0.1:8000 — Ollama/AGY/Mock 全対応)
.venv/bin/python -m krjp_payroll_guard.web_app

# 6. 公開ライブデモ配備 (Render Blueprint: render.yaml / Docker)
# - PUBLIC_DEMO_MODE=1 自動適用（ローカル CLI 非表示・レート制限・/healthz）
# - 任意: 環境変数 GEMINI_API_KEY 設定で無料 Gemini API ネイティブ Tool Calling 有効化
docker build -t krjp-payroll-guard . && docker run -p 8000:8000 -e PUBLIC_DEMO_MODE=1 krjp-payroll-guard
```
