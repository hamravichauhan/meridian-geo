# Meridian — Independent Geopolitical Intelligence & Data Brief Platform

> **Phase 0 Architecture & Verification Plan**
> Status: **Awaiting User Approval** (no application code written yet)
> Workspace: `/Volumes/Ravi's SSD/02_Projects_Archive/PROJECTS/GEO`

---

## 1. Proposed Project Name

- **Recommended Name:** **Meridian** (`meridian`)
  - **Masthead:** `Meridian` / `GEOPOLITICAL INTELLIGENCE`
  - **Why it fits:** Short, neutral, cartographic, zero hype, pairs naturally with the ExtrovertNerd editorial design language (`ExtrovertNerd` / `Tech Promise Ledger` / `Meridian`).
- **Alternatives (pick any before Phase 1):**
  - **GeoLedger** (`geoledger`) — explicitly echoes `Tech Promise Ledger` and emphasizes auditable receipts/numbers.
  - **Dispatch** (`dispatch`) — classic wire-service editorial tone.

---

## 2. Reusable Patterns Audited (Read-Only Reference Repos)

We audited `News_gen_new` and `Tech_Promise_Ledger` (read-only) and will port clean, standalone adaptations of these battle-tested modules:

| Pattern | Reference Source | What We Adopt in Meridian |
| :--- | :--- | :--- |
| **SSRF Guard + DNS Pinning** | `Tech_Promise_Ledger/db.py` (`_is_disallowed_ip`, `resolve_and_validate_external_url`, `safe_http_request`) | Blocks private/loopback/link-local/CGNAT/IPv4-mapped IPv6/metadata hosts (`169.254.169.254`, `*.internal`, `*.local`), pins resolved IPs per hop (`_pinned_dns_context`), validates every redirect hop (max 3), strips auth/cookie headers on cross-origin redirects, and enforces streaming `max_bytes`. |
| **SQLite WAL + FTS5** | `Tech_Promise_Ledger/db.py`, `News_gen_new/vault.py` | `PRAGMA journal_mode=WAL;`, `PRAGMA synchronous=NORMAL;`, `PRAGMA foreign_keys=ON;`, `PRAGMA busy_timeout=15000;`, plus FTS5 virtual tables (`dossiers_fts`, `articles_fts`) synced via `AFTER INSERT / UPDATE / DELETE` triggers. |
| **Reversible Migrations** | `Tech_Promise_Ledger/migrations.py` | `schema_migrations` table, mandatory pre-migration `.backup()` verified with `PRAGMA integrity_check`, idempotent `up()`/`down()` helpers. |
| **Verbatim Quote Verification** | `Tech_Promise_Ledger/extractor.py` (`verify_verbatim_quote`) | Whitespace-normalized case-insensitive exact substring match (`12..500` chars) against retrieved source text; extended in Meridian with a **Numeric Lock** against fetched API rows and source text. |
| **Page Snapshot Diffing** | `Tech_Promise_Ledger/receipts.py` (`page_snapshots` + `difflib.unified_diff`) | Strips `script/style/svg/nav/header/footer/aside/form`, hashes normalized text (`SHA-256`), computes line-by-line `difflib.unified_diff` only when hash changes, stores snapshots in SQLite. Extended in Meridian with global URL deduplication (`watched_urls` vs `watch_subscriptions`). |
| **HF Dataset Backup & Restore** | `Tech_Promise_Ledger/hf_sync.py` | Atomic `.backup()` + `PRAGMA integrity_check`, rolling generations (`meridian.db`, `meridian_prev.db`, `meridian_weekly.db`), **freshness guard** (never overwrite a newer/larger local DB with an older/smaller snapshot), shrink protection, and atomic swap removing stale `-wal`/`-shm`/`-journal` sidecars. |
| **ExtrovertNerd Design System** | `Tech_Promise_Ledger/DESIGN_TOKENS.md`, `static/tokens.css`, `static/style.css`, `templates/base.html` | Exact CSS variables (`--paper`, `--white`, `--surface-subtle`, `--ink`, `--muted`, `--subtle`, `--line`, `--accent`, `--accent-dark`, `--accent-text`, semantic status colors), `Inter` + `IBM Plex Mono`, `1200px` `.shell`, `68px` sticky header, horizontal scroll filter chips, sticky table headers that stack into `data-label` cards under `640px`, `44px` mobile touch targets, `prefers-reduced-motion`, zero gradients/glows/emojis. |

---

## 3. Live API Verification Results (Phase 0 Probe)

All candidate free official endpoints were probed live with zero API keys:

### Verified Working (200 OK — Primary Connectors for V1)

| Connector | Endpoint / Method | Live Status & Latency | Data Provided (Zero Keys) |
| :--- | :--- | :--- | :--- |
| **World Bank API v2** | `api.worldbank.org/v2/country/{iso}/indicator/{ind}?format=json` | `200 OK` (286–4947ms) | GDP (`NY.GDP.MKTP.CD`), Trade % GDP (`NE.TRD.GNFS.ZS`), CPI Inflation (`FP.CPI.TOTL.ZG`), Military Exp % GDP (`MS.MIL.XPND.GD.ZS`), Energy Imports % (`EG.IMP.CONS.ZS`), External Debt. |
| **IMF DataMapper v1** | `www.imf.org/external/datamapper/api/v1/{ind}/{iso}` *(requires honest `Meridian/1.0` UA, not browser UA)* | `200 OK` (745–1127ms) | Real GDP Growth (`NGDP_RPCH`), Inflation (`PCPIPCH`), Govt Gross Debt % GDP (`GGXWDG_NGDP`), Current Account % GDP (`BCA_NGDPD`), incl. multi-year IMF forecasts. |
| **UN Comtrade Public Preview** | `comtradeapi.un.org/public/v1/preview/C/A/HS?...` | `200 OK` (4297ms) | Official bilateral merchandise trade flows & partner export/import dependency by HS commodity code. |
| **World Bank Commodity Pink Sheet** | `thedocs.worldbank.org/.../CMO-Historical-Data-Monthly.xlsx` | `200 OK` (122ms) | Official monthly Brent & WTI crude oil, US/EU/Japan LNG & natural gas, coal, gold, copper, wheat, fertilizers (1960–present). Cached locally & refreshed weekly. |
| **EIA Petroleum Hist + OWID Energy** | `eia.gov/dnav/pet/hist_xls/RBRTEm.xls` & `raw.githubusercontent.com/owid/energy-data/...` | `200 OK` (408–410ms) | Backup oil/energy series and country energy-mix dependency metrics. |
| **Frankfurter (ECB) FX** | `api.frankfurter.app/{start}..{end}?from=USD&to=INR,EUR,CNY,...` | `200 OK` (500ms) | 5-year daily FX series (USD, EUR, INR, CNY, JPY, GBP, etc.) directly from ECB reference rates. |
| **OFAC SLS + OpenSanctions Bulk** | `sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/SDN.CSV` & `data.opensanctions.org/datasets/latest/sanctions/index.json` | `200 OK` (1627–1754ms) | Live US OFAC SDN list + OpenSanctions consolidated metadata (OFAC, EU, UN, UK HMT) for sanctions count & designation lookups. |
| **Tier-1 Official & Regional RSS** | UN News, Federal Reserve, ECB Press, WTO News, US State Dept, The Hindu Int'l, SCMP Asia/World, BBC World, Al Jazeera, DW World, France24 | `200 OK` (105–3453ms) | Multi-region breaking coverage across US, EU, India, China/Indo-Pacific, Middle East, and multilateral bodies. |

### Blocked / Deprecated Endpoints Identified & Replaced

| Endpoint | Probe Result | Mitigation in Meridian |
| :--- | :--- | :--- |
| **FRED `fredgraph.csv`** | `403 Forbidden` (WAF block) | Replaced by **World Bank Pink Sheet Monthly** (122ms) + **EIA direct** (408ms) for Brent/WTI/LNG/metals. |
| **ReliefWeb v1 / v2** | `410 Gone` (v1) / `403 Forbidden` (v2 requires pre-approved appname) | Replaced by **UN News RSS** + **US State Dept RSS** + **multi-region RSS**; ReliefWeb kept optional if user registers an approved appname later. |
| **GDELT 2.0 Doc API** | SSL handshake timeout (`8.2s`) | Treated as an **optional, non-blocking enrichment connector** with a 6s circuit breaker and zero hard dependency. |
| **PIB India RSS / MEA HTML** | `403` (PIB) / HTML page (MEA) | Covered via **The Hindu Int'l RSS** + **SCMP** for wire ingestion, and **Live URL Watcher** for official ministry notice pages. |

---

## 4. System Architecture (HF 16 GB CPU Space — \$0/mo)

```
                         ┌──────────────────────────────────────────────┐
                         │   Hugging Face CPU Space (2 vCPU, 16 GB RAM) │
                         └──────────────────────────────────────────────┘
                                                │
       ┌────────────────────────────────────────┼────────────────────────────────────────┐
       ▼                                        ▼                                        ▼
┌─────────────────────┐              ┌─────────────────────┐                  ┌─────────────────────┐
│  FastAPI + Jinja2   │              │  Background Worker  │                  │   SQLite (WAL+FTS5) │
│  Web & Embed Server │◄────────────►│  (Single Async/Proc │◄────────────────►│   data/meridian.db  │
│  (Pre-computed JSON │  reads only  │   Job Queue)        │   writes via     │  + HF Dataset Sync  │
│   & cached HTML)    │  on GET      │                     │   serialized tx  │  (Freshness Guard)  │
└─────────────────────┘              └─────────────────────┘                  └─────────────────────┘
       │                                        │
       │ ECharts (theme-synced)                 ├─ 1. RSS Harvester (15-min cycle, SSRF-guarded)
       │ CSV Export / iframe Embed              ├─ 2. Fuzzy Dedupe + TF-IDF Event Clustering → Dossiers
       │ URL Watcher UI + Diffs                 ├─ 3. Official API Data Fetchers (WB, IMF, Comtrade, Pink Sheet, FX, OFAC)
       ▼                                        ├─ 4. Local LLM Worker (Qwen2.5-3B-Instruct-Q4_K_M via llama-cpp-python)
  Browser (Light/Dark)                          │     └─ Deterministic rule-based fallback when disabled/loading
                                                ├─ 5. Number & Verbatim Quote Lock (Deterministic Post-Verifier)
                                                └─ 6. Global URL Watcher Scheduler (SHA-256 + unified diff + Telegram/Email hooks)
```

### Memory & CPU Budget (2 vCPUs, 16 GB RAM, No GPU)
- **FastAPI + Uvicorn (1 worker):** ~180 MB RAM
- **SQLite WAL + in-memory cache:** ~150 MB RAM
- **TF-IDF / scikit-learn (or pure-Python/NumPy sparse) clustering:** ~100 MB RAM
- **`Qwen2.5-3B-Instruct-Q4_K_M` via `llama-cpp-python` (`n_ctx=4096`, `n_threads=2`):** ~2.2–2.6 GB RAM (loaded lazily in background worker; single-job queue so web requests never contend with inference)
- **Total Peak Footprint:** ~3.2 GB RAM (leaves >12 GB headroom on HF 16 GB CPU Space).

### Zero-Hallucination "Number & Quote Lock" (Non-Negotiable Gate)
Every Dossier synthesis (whether from `Qwen2.5-3B` or deterministic fallback) MUST pass `verifier.py` before being published to `dossiers`:
1. **Context-Only Prompting:** The LLM receives ONLY (a) cleaned article excerpts from the clustered sources and (b) a JSON `fact_sheet` of pre-fetched official API values (`id`, `metric`, `value`, `unit`, `year`, `source`). It is instructed to cite `[FACT:<id>]` or quote verbatim.
2. **Verbatim Quote Lock:** Every quote in `quotes[]` is verified via `verify_verbatim_quote(quote, source_text)` (whitespace-normalized exact substring, `12..500` chars). Any quote failing match is **stripped** and logged to `verification_audit`.
3. **Numeric Lock:** Every numeric token extracted from LLM-generated prose (percentages, dollar/currency amounts, billions/millions, barrel/ton figures, years/dates in claims) is checked against:
   - The dossier's `fact_sheet` values (exact match or standard rounded display, e.g., `6.82` -> `6.8%`, `3450000000000` -> `\$3.45T`), OR
   - Numeric tokens present verbatim in the clustered source texts.
   - Any ungrounded number causes that specific bullet/sentence to be **flagged (`unverified_number`) and stripped or replaced** by the deterministic grounded summary.
4. **Confirmed vs. Unverified Split:** Claims backed by >=2 independent sources OR a Tier-1 official source (UN, WTO, Fed, ECB, State Dept, OFAC) are labeled `CONFIRMED`; single-source or developing wire reports are explicitly bucketed under `DEVELOPING / UNVERIFIED`.

---

## 5. SQLite Database Schema (`data/meridian.db`)

WAL mode (`journal_mode=WAL`), `foreign_keys=ON`, reversible migrations in `migrations.py`:

```sql
-- 1. Schema versioning
CREATE TABLE schema_migrations (
    version      TEXT PRIMARY KEY,
    applied_at   TEXT NOT NULL,
    notes        TEXT DEFAULT ''
);

-- 2. Raw ingested wire & official RSS items
CREATE TABLE articles (
    id              TEXT PRIMARY KEY,          -- sha256(canonical_url)[:24]
    title           TEXT NOT NULL,
    summary         TEXT DEFAULT '',
    body_excerpt    TEXT DEFAULT '',           -- cleaned text up to 4000 chars for quote/number lock
    url             TEXT UNIQUE NOT NULL,
    source_name     TEXT NOT NULL,
    source_tier     INTEGER NOT NULL DEFAULT 2, -- 1=Official Gov/UN/CB, 2=Tier-1 Wire/Regional
    region          TEXT DEFAULT 'GLOBAL',     -- US, EU, IN, CN, INDO_PACIFIC, MENA, GLOBAL
    pillar          TEXT DEFAULT 'trade',      -- trade, energy, sanctions, defense
    published_at    TEXT NOT NULL,
    first_seen_at   TEXT NOT NULL,
    title_norm      TEXT NOT NULL,             -- for fuzzy wire deduplication
    content_hash    TEXT NOT NULL,
    dossier_id      INTEGER REFERENCES dossiers(id)
);

-- 3. Clustered geopolitical Intelligence Briefs (Dossiers)
CREATE TABLE dossiers (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    slug                TEXT UNIQUE NOT NULL,
    title               TEXT NOT NULL,
    pillar              TEXT NOT NULL CHECK (pillar IN ('trade', 'energy', 'sanctions', 'defense')),
    region              TEXT NOT NULL DEFAULT 'GLOBAL',
    countries_json      TEXT NOT NULL DEFAULT '[]',   -- ISO3 codes e.g. ["IND","USA","CHN"]
    event_date          TEXT NOT NULL,                -- YYYY-MM-DD marker for charts
    status              TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived', 'draft')),
    -- Pre-computed verified synthesis payload (JSON)
    brief_bullets_json  TEXT NOT NULL DEFAULT '[]',   -- 4 neutral verified bullets
    confirmed_json      TEXT NOT NULL DEFAULT '[]',   -- Confirmed facts w/ citations
    unverified_json     TEXT NOT NULL DEFAULT '[]',   -- Developing / single-source claims
    timeline_json       TEXT NOT NULL DEFAULT '[]',   -- Chronological events
    quotes_json         TEXT NOT NULL DEFAULT '[]',   -- Verbatim-locked primary quotes
    impact_matrix_json  TEXT NOT NULL DEFAULT '{}',   -- {immediate, medium_term, structural, watch_triggers}
    synthesis_mode      TEXT NOT NULL DEFAULT 'deterministic', -- 'qwen2.5-3b' | 'deterministic'
    verification_status TEXT NOT NULL DEFAULT 'verified',      -- 'verified' | 'stripped_partial'
    source_count        INTEGER NOT NULL DEFAULT 1,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

-- 4. Auditable Fact & Number Sheet (100% API-sourced, never LLM-invented)
CREATE TABLE dossier_facts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    dossier_id      INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
    metric_name     TEXT NOT NULL,             -- e.g. "India-US Bilateral Merchandise Trade"
    metric_value    TEXT NOT NULL,             -- formatted display e.g. "$118.2B"
    raw_value       REAL,                      -- numeric value for verifier lock
    unit            TEXT DEFAULT '',           -- USD, %, USD/bbl, count
    period          TEXT NOT NULL,             -- e.g. "2024" or "2026-11"
    country_iso3    TEXT DEFAULT '',
    dataset_name    TEXT NOT NULL,             -- e.g. "UN Comtrade", "World Bank WDI", "IMF WEO"
    source_url      TEXT NOT NULL,             -- direct clickable API/dataset citation
    fetched_at      TEXT NOT NULL
);

-- 5. Pre-computed Interactive Chart Series (ECharts JSON + CSV source)
CREATE TABLE dossier_charts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    dossier_id      INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
    chart_key       TEXT NOT NULL,             -- e.g. "bilateral_trade", "brent_5y", "fx_usd_inr"
    title           TEXT NOT NULL,
    subtitle        TEXT DEFAULT '',
    chart_type      TEXT NOT NULL CHECK (chart_type IN ('line', 'bar', 'stacked_bar', 'area')),
    unit            TEXT DEFAULT '',
    event_date      TEXT DEFAULT '',           -- vertical event-date marker line
    series_json     TEXT NOT NULL,             -- normalized [{name, points: [{x, y}]}]
    dataset_name    TEXT NOT NULL,
    source_url      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE(dossier_id, chart_key)
);

-- 6. Cached Official API Responses (prevents rate-limiting & speeds up rebuilds)
CREATE TABLE api_cache (
    cache_key       TEXT PRIMARY KEY,          -- sha256(provider + params)
    provider        TEXT NOT NULL,
    payload_json    TEXT NOT NULL,
    source_url      TEXT NOT NULL,
    fetched_at      TEXT NOT NULL,
    expires_at      TEXT NOT NULL
);

-- 7. Verification Audit Log (records every stripped quote/number for transparency)
CREATE TABLE verification_audit (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    dossier_id      INTEGER REFERENCES dossiers(id) ON DELETE CASCADE,
    check_type      TEXT NOT NULL,             -- 'quote_lock' | 'number_lock'
    passed          INTEGER NOT NULL,
    raw_excerpt     TEXT DEFAULT '',
    reason          TEXT DEFAULT '',
    created_at      TEXT NOT NULL
);

-- 8. Live URL Watcher (Globally deduplicated URLs + per-subscriber alerts)
CREATE TABLE watched_urls (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    url                 TEXT UNIQUE NOT NULL,
    url_hash            TEXT UNIQUE NOT NULL,
    label               TEXT DEFAULT '',
    dossier_id          INTEGER REFERENCES dossiers(id) ON DELETE SET NULL,
    check_interval_min  INTEGER NOT NULL DEFAULT 60,
    last_checked_at     TEXT DEFAULT '',
    last_status_code    INTEGER DEFAULT 0,
    last_snapshot_hash  TEXT DEFAULT '',
    consecutive_errors  INTEGER NOT NULL DEFAULT 0,
    active              INTEGER NOT NULL DEFAULT 1,
    created_at          TEXT NOT NULL
);

CREATE TABLE page_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    watched_url_id  INTEGER NOT NULL REFERENCES watched_urls(id) ON DELETE CASCADE,
    snapshot_hash   TEXT NOT NULL,
    cleaned_text    TEXT NOT NULL,             -- truncated to 25,000 chars
    diff_unified    TEXT DEFAULT '',           -- clean line-by-line diff vs previous snapshot
    changed         INTEGER NOT NULL DEFAULT 0,
    captured_at     TEXT NOT NULL
);

CREATE TABLE watch_subscriptions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    watched_url_id  INTEGER NOT NULL REFERENCES watched_urls(id) ON DELETE CASCADE,
    subscriber_key  TEXT NOT NULL,             -- hashed email / telegram chat_id / web session token
    channel         TEXT NOT NULL CHECK (channel IN ('web', 'telegram', 'email')),
    destination     TEXT DEFAULT '',           -- telegram chat_id or email address
    active          INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    UNIQUE(watched_url_id, subscriber_key, channel)
);

-- 9. FTS5 Full-Text Search
CREATE VIRTUAL TABLE dossiers_fts USING fts5(
    title, brief_bullets_json, countries_json, pillar,
    content='dossiers', content_rowid='id'
);
CREATE VIRTUAL TABLE articles_fts USING fts5(
    title, summary, source_name,
    content='articles', content_rowid='rowid'
);
```

---

## 6. Folder & Module Layout

Clean standalone repository inside `/Volumes/Ravi's SSD/02_Projects_Archive/PROJECTS/GEO`:

```
GEO/
├── plan.md                      # This Phase 0 architecture & verification plan
├── DEPLOY_PLAN.md               # Phase 5: HF 16GB CPU Space deployment guide
├── Dockerfile                   # Phase 5: Python 3.11 + llama-cpp-python CPU build
├── requirements.txt             # Pinned lightweight deps (fastapi, uvicorn, jinja2, requests, feedparser, bs4, openpyxl, huggingface_hub)
├── app.py                       # FastAPI web app, routes, API endpoints, CSP/rate-limit middleware
├── config.py                    # Env config, pillar taxonomy, ISO3 country registry, Tier-1 RSS list, rate limits
├── db.py                        # SQLite WAL + FTS5 connection, schema init, SSRF guard (`safe_http_request`)
├── migrations.py                # Reversible migrations with pre-migration backup & integrity_check
├── hf_sync.py                   # HF Dataset backup/restore with freshness & shrink guards
├── harvester.py                 # Phase 1: SSRF-safe RSS harvester + fuzzy wire dedupe
├── clusterer.py                 # Phase 1: Local TF-IDF + entity/time-window clustering into Dossiers
├── connectors/                  # Phase 2: Free official data APIs (with api_cache)
│   ├── __init__.py
│   ├── worldbank.py             # World Bank v2 indicators
│   ├── imf.py                   # IMF DataMapper v1 (honest UA)
│   ├── comtrade.py              # UN Comtrade public preview bilateral trade
│   ├── commodities.py           # World Bank Pink Sheet Monthly + EIA + Frankfurter ECB FX
│   └── sanctions.py             # OFAC SLS SDN + OpenSanctions index
├── facts.py                     # Phase 2: Auditable Fact Sheet & Chart Series builder
├── verifier.py                  # Phase 2: Deterministic Number & Verbatim Quote Lock
├── synthesizer.py               # Phase 3: Qwen2.5-3B-Instruct-Q4_K_M (llama-cpp-python) + deterministic fallback + Future Impact Matrix
├── worker.py                    # Phase 3: Single-process background queue (harvest → cluster → fetch → synthesize → watch)
├── watcher.py                   # Phase 4: Globally deduplicated URL Watcher + cleaned diff + Telegram/Email alert hooks
├── static/
│   ├── tokens.css               # Exact ExtrovertNerd shared design tokens (dark & light)
│   ├── style.css                # Editorial layout, responsive tables→cards (<640px), 44px touch targets
│   ├── charts.js                # Theme-synced ECharts wrapper + CSV export + iframe embed helper
│   └── echarts.min.js           # Self-hosted lightweight ECharts bundle (zero external CDN flakiness)
├── templates/
│   ├── base.html                # ExtrovertNerd-matched 68px sticky header, 4-5 nav links, Light/Dark toggle
│   ├── index.html               # Dossier feed with pillar chips, region filter, search, featured data brief
│   ├── dossier.html             # Full Intelligence Brief: 4-bullet brief, Confirmed/Unverified, Charts, Fact Sheet, 3-Horizon Matrix, Timeline, Quotes
│   ├── embed_chart.html         # Minimal theme-aware iframe embed for any dossier chart
│   ├── watcher.html             # Live URL & Story Update Watcher + clean line-by-line diff viewer
│   └── methodology.html         # Zero-Hallucination Number & Quote Lock + Official Data Sources documentation
└── tests/                       # Isolated temp-DB unit & security test suite
    ├── test_phase1_engine.py
    ├── test_phase2_connectors_and_lock.py
    ├── test_phase3_synthesizer.py
    ├── test_phase4_ui_and_watcher.py
    └── test_phase5_security_and_hf_sync.py
```

---

## 7. Editorial UI Wireframes (ExtrovertNerd Visual System)

**Design Rules Preserved 1:1:**
- Light canvas `#f7f7f4` / card `#fdfdfb` / ink `#171916` | Dark canvas `#131412` / card `#1b1d1a` / ink `#e8e8e2`
- Accent `#b8401b` (primary CTA fill, `#fff` text, 5.2:1) / `#e85d35` (active nav underline only)
- `Inter` (16px body, 1.6 line-height) + `IBM Plex Mono` (11–12px labels, dates, ISO3 tags, numerical tables)
- Zero gradients, zero glows, zero emojis, zero hype copy, `44px` min mobile touch targets, `prefers-reduced-motion`.

### A. Home Feed (`/` — Desktop 1280px)
```
┌──────────────────────────────────────────────────────────────────────────────┐
│ [M] Meridian  GEOPOLITICAL INTELLIGENCE | Briefs  Data  Watcher  Methodology │
│                                           [ 42 briefs ]  [ Dark ]            │
├──────────────────────────────────────────────────────────────────────────────┤
│ [All Pillars] [Trade & Tariffs] [Energy & Commodities] [Sanctions & FX]      │
│ [Defense & Flashpoints]             [ Region: All ▾ ]  [ Search briefs... ]  │
├──────────────────────────────────────┬───────────────────────────────────────┤
│ LEAD INTELLIGENCE BRIEF (border-top) │ LIVE DATA SNAPSHOT (ECharts inline)   │
│ TRADE · US · IN · CN · 2026-12-21    │ ┌───────────────────────────────────┐ │
│ US-India Tariff Schedule Review      │ │ Brent Crude (5Y) w/ Event Marker  │ │
│ • 4 verified bullets (Number-Locked) │ │ ─────────┬─────── (live hover)    │ │
│ • 12 official facts · 3 live charts  │ └───────────────────────────────────┘ │
│ [Read Full Brief ->]  [Watch URL]    │ Source: World Bank Pink Sheet · CSV   │
├──────────────────────────────────────┴───────────────────────────────────────┤
│ LATEST VERIFIED BRIEFS (2-col grid on desktop, 1-col on mobile <=740px)      │
│ ┌──────────────────────────────────┐  ┌──────────────────────────────────┐   │
│ │ ENERGY · EU · 6 SOURCES · VERIF  │  │ SANCTIONS · US · 4 SOURCES       │   │
│ │ European LNG Storage Drawdown    │  │ OFAC Maritime Sanctions Update   │   │
│ │ 1-line neutral takeaway...       │  │ 1-line neutral takeaway...       │   │
│ │ 8 facts · 2 charts · 2 quotes    │  │ 5 facts · 1 chart · 3 quotes     │   │
│ └──────────────────────────────────┘  └──────────────────────────────────┘   │
└──────────────────────────────────────────────────────────────────────────────┘
```

### B. Dossier Detail (`/brief/{slug}` — Core Product Page)
```
┌──────────────────────────────────────────────────────────────────────────────┐
│ ← All Briefs   TRADE & TARIFFS · IND / USA · EVENT: 2026-12-21 · VERIFIED    │
│ H1: US-India Bilateral Tariff Review & Export Exposure                       │
│ [4-Bullet Neutral Brief]  (every figure linked to Fact Sheet row)            │
├──────────────────────────────────────┬───────────────────────────────────────┤
│ CONFIRMED (Tier-1 / Multi-Source)    │ DEVELOPING / UNVERIFIED               │
│ • Official USTR notice published...  │ • Unconfirmed reports of sector...    │
│ • WTO tariff schedule shows 14.2%... │   (Single source: Wire X)             │
├──────────────────────────────────────┴───────────────────────────────────────┤
│ INTERACTIVE DATA GRAPHS (Theme-Synced ECharts — reads CSS vars on toggle)    │
│ [ Bilateral Trade (Comtrade) ] [ USD/INR 5Y (ECB) ] [ GDP & Debt (IMF) ]     │
│ ┌──────────────────────────────────────────────────────────────────────────┐ │
│ │  Interactive Chart + Dashed Vertical Event-Date Marker (2026-12-21)      │ │
│ └──────────────────────────────────────────────────────────────────────────┘ │
│ Dataset: UN Comtrade Public API  [ Download CSV ]  [ Copy Embed <iframe> ]   │
├──────────────────────────────────────────────────────────────────────────────┤
│ AUDITABLE FACT & NUMBER SHEET (Sticky thead; stacks to cards <640px)         │
│ METRIC                  | VALUE   | PERIOD | DATASET      | SOURCE           │
│ Bilateral Goods Trade   | $118.2B | 2024   | UN Comtrade  | [Direct Link ↗]  │
│ India Real GDP Growth   | 6.5%    | 2026   | IMF WEO      | [Direct Link ↗]  │
├──────────────────────────────────────────────────────────────────────────────┤
│ DATA-GROUNDED FUTURE IMPACT MATRIX (3-Horizon)                               │
│ [ 0–30 DAYS: Immediate ]   [ 3–12 MONTHS: Medium ]   [ 1–5 YEARS: Struct. ]  │
│ • Tied to Fact #1, #3...   • Trade winners/losers... • Supply chain shift... │
│ WATCH-TRIGGERS: 2027-01-15 Tariff comment deadline · [Watch Official URL →]  │
├──────────────────────────────────────────────────────────────────────────────┤
│ CHRONOLOGICAL TIMELINE & VERBATIM PRIMARY QUOTES (Quote-Locked)              │
│ > "Exact verbatim quote from official release..." — Official Source (Date)   │
└──────────────────────────────────────────────────────────────────────────────┘
```

### C. Live URL & Story Watcher (`/watcher`)
```
┌──────────────────────────────────────────────────────────────────────────────┐
│ LIVE OFFICIAL URL WATCHER (SSRF-Guarded · Globally Deduplicated)             │
│ [ https://ustr.gov/issue-areas/...                 ] [ Alert: Web/TG/Email ] │
│ [ Watch Official URL (Free: up to 5 active watches per user) ]               │
├──────────────────────────────────────────────────────────────────────────────┤
│ MONITORED OFFICIAL PAGES (Deduplicated: 1 scrape serves all subscribers)     │
│ USTR Tariff Notice · Checked 12m ago · 14 watchers · CHANGED 2h ago          │
│ ┌──────────────────────────────────────────────────────────────────────────┐ │
│ │ - Effective date: January 1, 2027 (15% ad valorem)                       │ │
│ │ + Effective date: February 15, 2027 (18% ad valorem, Annex B revised)    │ │
│ └──────────────────────────────────────────────────────────────────────────┘ │
└──────────────────────────────────────────────────────────────────────────────┘
```

### D. Mobile (`360px` Responsive Rules)
- Header collapses cleanly (`60px` height) with horizontally scrollable nav/pillar chips (`-webkit-overflow-scrolling: touch`, no scrollbar).
- All buttons, filter pills, tabs, and inputs enforce `min-height: 44px`.
- Fact & Number Sheet table hides `<thead>` under `640px` and renders each `<tr>` as a crisp bordered card with `td::before { content: attr(data-label); }` in `IBM Plex Mono`.
- ECharts containers auto-resize via `ResizeObserver` and listen for `data-theme` attribute mutations to re-apply `--paper`, `--ink`, `--muted`, `--line`, and `--accent` instantly on Light/Dark toggle.

---

## 8. Phased Build Plan (Strict One-Phase-at-a-Time Execution)

- **Phase 1 — Core Engine:** SQLite schema (`db.py`), reversible migrations (`migrations.py`), SSRF guard (`safe_http_request`), Tier-1 official & multi-region RSS harvester (`harvester.py`), fuzzy wire deduplication, and local TF-IDF/entity Event Clustering into Dossiers (`clusterer.py`), plus `tests/test_phase1_engine.py` (isolated temp DBs).
- **Phase 2 — Fact & Data Connectors + Number/Quote Lock:** Live connectors (`worldbank.py`, `imf.py`, `comtrade.py`, `commodities.py`, `sanctions.py`) with `api_cache`, auditable Fact Sheet & Chart Series builder (`facts.py`), and deterministic Python Number & Verbatim Quote Lock (`verifier.py`), plus `tests/test_phase2_connectors_and_lock.py`.
- **Phase 3 — Local LLM Synthesizer + Future Impact Engine:** Background worker (`worker.py`) + `synthesizer.py` running `Qwen2.5-3B-Instruct-Q4_K_M` via `llama-cpp-python` (with deterministic rule-based fallback when disabled/loading), generating 4-bullet brief, Confirmed vs. Unverified split, and 3-Horizon Future Impact Matrix + Watch-Triggers—strictly gated by `verifier.py`, plus `tests/test_phase3_synthesizer.py`.
- **Phase 4 — Interactive Charts UI + URL Diff Watcher:** FastAPI + Jinja2 frontend (`app.py`, `templates/`, `static/`) matching ExtrovertNerd's exact design tokens, theme-synced ECharts with event-date markers + 1-click CSV download + 1-click `<iframe>` embed, and globally deduplicated SSRF-safe URL Watcher (`watcher.py`) with cleaned line-by-line diffing + Telegram/Email alert hooks, plus `tests/test_phase4_ui_and_watcher.py`.
- **Phase 5 — Hardening & Free HF Deploy:** Security test suite (SSRF private/IPv6/redirect bypass, XSS escaping, CSP headers, POST rate limiting), HF Dataset backup/restore with freshness guard (`hf_sync.py`), Lighthouse accessibility audit (`>=90` at `360px` & `1280px` in dark & light themes), and `Dockerfile` + `DEPLOY_PLAN.md` for HF 16 GB CPU Space.
