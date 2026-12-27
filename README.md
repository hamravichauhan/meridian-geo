---
title: Meridian — Geopolitical Intelligence & Data Briefs
emoji: 🌍
colorFrom: gray
colorTo: red
sdk: gradio
sdk_version: 6.33.0
python_version: '3.12'
app_file: app.py
pinned: false
---

# Meridian — Independent Geopolitical Intelligence & Data Briefs

**Live Demo:** [meridian-geo.ravichauhanbhai26.workers.dev](https://meridian-geo.ravichauhanbhai26.workers.dev)

A neutral, zero-hype, **`$0/month`** geopolitical intelligence and macro-data brief platform covering **Trade & Tariffs**, **Energy & Commodities**, **Sanctions & Currency**, and **Defense & Flashpoints** — engineered around verifiable primary-source data, self-hosted open-weight AI (`Qwen3-4B-Instruct`), and a strict zero-hallucination **Number & Verbatim Quote Lock**.

---

## Why This Exists

Geopolitical news is flooded with punditry, unverified social claims, and hallucinated AI summaries. **Meridian** treats geopolitics as an auditable data discipline:
1. **Zero-Hallucination "Number & Verbatim Quote Lock" (`verifier.py`):** Every numeric claim in an AI brief must match pre-fetched official API data (`dossier_facts`) or source text; every quote must match verbatim (`12..500` chars). Anything ungrounded is automatically stripped and audited.
2. **Confirmed vs. Developing Split:** Facts backed by `≥2` independent sources or a Tier-1 official body (UN, WTO, Fed, ECB, US State Dept, OFAC) are separated from developing single-source wire reports.
3. **100% `$0/month` & Zero External LLM APIs:** Powered by FastAPI + SQLite (WAL + FTS5) + self-hosted `Qwen/Qwen3-4B-Instruct-2507` on Hugging Face ZeroGPU behind a Cloudflare Worker edge proxy.

---

## System Architecture

```text
  [50+ Verified Global & Official RSS Feeds]     [Zero-Key Official Data APIs]
  UN News · Fed · ECB · WTO · US State Dept      World Bank v2 · IMF DataMapper
  The Hindu · SCMP · BBC · Al Jazeera · DW       UN Comtrade · BIS · IMF PortWatch
                                                 WB Pink Sheet · EIA · Frankfurter FX
                                                 US Treasury OFAC SDN · OpenSanctions
                    │                                            │
                    └────────────────────┬───────────────────────┘
                                         ▼
       ┌─────────────────────────────────────────────────────────────┐
       │   Meridian Engine (FastAPI + SQLite WAL/FTS5 + ZeroGPU)     │
       │   • Fuzzy Wire Deduplication & TF-IDF Story Clustering      │
       │   • Self-Hosted Qwen3-4B-Instruct (bfloat16 on ZeroGPU)     │
       │   • Deterministic Number & Verbatim Quote Lock (verifier.py)│
       │   • Confirmed vs. Developing/Unverified Fact Split          │
       │   • SSRF-Safe Live Official URL Watcher (SHA-256 + Diffs)   │
       │   • Private HF Dataset Sync (Integrity + Freshness Guard)   │
       └─────────────────────────────────┬───────────────────────────┘
                                         │ Edge Proxy + Caching
                                         ▼
        [Cloudflare Worker: meridian-geo.ravichauhanbhai26.workers.dev]
```

---

## Core Capabilities

- **Official Zero-Key Global Data Connectors (`connectors/`):** Live structured metrics from **World Bank API v2**, **IMF DataMapper**, **UN Comtrade**, **BIS**, **IMF PortWatch** (maritime chokepoints), **World Bank Commodity Pink Sheet & EIA**, **ECB Frankfurter FX**, and **US Treasury OFAC SDN / OpenSanctions**.
- **Interactive Editorial Workbench & Mobile PWA:**
  - Global Briefs (`/`), Deep Dossiers (`/brief/{slug}`) with theme-synced ECharts, vertical event markers, 1-click **CSV / Markdown export**, Share Cards, and `<iframe>` chart embeds.
  - Interactive **World Map** (`/map`), **Country Profiles** (`/countries`, `/country/{iso3}`), **Bilateral Country Comparator** (`/compare/{pair}`), **Story Arcs** (`/arcs`), **Global Event Calendar** (`/calendar`), **Live Daily Macro Pulse**, and **Daily Digest** (`/daily`, `/daily.xml`, `/feed.json`, `/rss.xml`).
  - Full mobile compatibility (4-tab mobile navigation, touch-friendly map & charts, PWA manifest, Light & Dark editorial themes).
- **SSRF-Safe Live Official URL Watcher (`watcher.py`):** Globally deduplicated monitoring of government, tariff, and sanctions notice pages via SHA-256 hashing and clean `difflib` unified diffs.
- **Data-Grounded 3-Horizon Impact Matrix:** Structured Immediate (`0–30d`), Medium-Term (`3–12m`), and Structural (`1–5y`) exposure + watch triggers on every major dossier.

---

## Engineering & Security Guardrails

| Guardrail | Implementation |
|---|---|
| **Test-DB Isolation** | `MERIDIAN_TESTING=1` (`assert_test_db_isolated`) hard-blocks tests from ever touching production `data/meridian.db`. |
| **DNS-Pinned SSRF Guard** | Blocks private, loopback, link-local, CGNAT, and metadata IPs across every redirect hop with strict byte limits. |
| **Number & Quote Lock** | `verifier.py` enforces exact verbatim quote matching and numeric grounding against official API `dossier_facts`. |
| **Resilient Persistence** | SQLite WAL + FTS5 with reversible `.backup()`-verified migrations and freshness/shrink-guarded private HF Dataset sync. |

---

## Local Development & Tests

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
MERIDIAN_TESTING=1 .venv/bin/python -m unittest discover -s tests -v
.venv/bin/uvicorn app:app --reload --port 7860
```

See [plan.md](plan.md) for the full architecture blueprint.

---

## Related Projects in This Ecosystem
- **[Causal Lab (`MarketAnalysis`)](https://github.com/hamravichauhan/MarketAnalysis)** — Maps Meridian + ExtrovertNerd signals and SEC/NSE filings to 150 global stocks with a forward SHA-256 track record ([Live Demo](https://causal-lab.ravichauhanbhai26.workers.dev))
- **[ExtrovertNerd (`extrovertnerd-intel`)](https://github.com/hamravichauhan/extrovertnerd-intel)** — Autonomous 13-vertical tech intelligence portal, MCP server & multi-channel publisher ([Live Demo](https://extrovertnerd.ravichauhanbhai26.workers.dev))

---

## License & Intellectual Property

**Copyright © 2026 Ravi Chauhan — All Rights Reserved.**

This repository is **source-available for portfolio, technical, and hackathon review only**. No permission is granted to copy, redistribute, re-host, modify, or commercialize this codebase without prior written permission. All production databases, private datasets, and credentials remain strictly private and excluded from this repository. See [LICENSE](LICENSE) for full terms.
