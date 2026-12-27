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

A neutral, zero-hype, **`$0/month`** geopolitical intelligence and macro-data brief platform covering **Trade & Tariffs**, **Energy & Commodities**, **Sanctions & Currency**, and **Defense & Flashpoints** — engineered around verifiable primary-source data, self-hosted open-weight AI, and a strict zero-hallucination **Number & Verbatim Quote Lock**.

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

- **Zero-Hallucination "Number & Verbatim Quote Lock" (`verifier.py`):** Every numeric claim in AI-synthesized briefs (`Qwen/Qwen3-4B-Instruct-2507` on ZeroGPU with deterministic fallback) is verified against pre-fetched official API data (`dossier_facts`) or retrieved source text; every quote must match verbatim (`12..500` chars). Ungrounded numbers or quotes are stripped and logged to `verification_audit`.
- **Official Zero-Key Global Data Connectors (`connectors/`):** Live data from **World Bank API v2**, **IMF DataMapper**, **UN Comtrade**, **BIS**, **IMF PortWatch** (maritime chokepoints), **World Bank Commodity Pink Sheet / EIA**, **ECB Frankfurter FX**, and **US Treasury OFAC SDN / OpenSanctions**.
- **Interactive Editorial Workbench & Mobile PWA:**
  - Global Briefs (`/`), Deep Dossiers (`/brief/{slug}`) with theme-synced ECharts, 1-click CSV export, Markdown export, Share Cards, and `<iframe>` embeds.
  - Interactive World Map (`/map`), Country Profiles (`/countries`, `/country/{iso3}`), Bilateral Country Comparator (`/compare/{pair}`), Story Arcs (`/arcs`), Global Event Calendar (`/calendar`), Live Daily Macro Pulse, and Daily Digest (`/daily`, `/daily.xml`, `/feed.json`, `/rss.xml`).
  - Full mobile compatibility (4-tab mobile nav, touch-friendly map & ECharts, PWA manifest, Light & Dark editorial themes).
- **SSRF-Safe Live Official URL Watcher (`watcher.py`):** Globally deduplicated monitoring of government, tariff, and sanctions notice pages via SHA-256 hashing and clean `difflib` unified diffs.
- **Hard Engineering Guardrails:** DNS-pinned SSRF protection across every redirect hop, `MERIDIAN_TESTING=1` production-DB isolation guard, reversible `.backup()`-verified SQLite migrations, and freshness/shrink-guarded private HF Dataset snapshots.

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

## License & Intellectual Property

**Copyright © 2026 Ravi Chauhan — All Rights Reserved.**

This repository is **source-available for portfolio, technical, and hackathon review only**. No permission is granted to copy, redistribute, re-host, modify, or commercialize this codebase without prior written permission. All production databases, private datasets, and credentials remain strictly private and excluded from this repository. See [LICENSE](LICENSE) for full terms.
