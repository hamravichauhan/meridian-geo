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

Free, auditable geopolitical intelligence briefs across **Trade & Tariffs**, **Energy & Commodities**, **Sanctions & Currency**, and **Defense & Flashpoints**—built to run at **\$0/month** on a single free Hugging Face 16 GB CPU Space.

## Core Capabilities
- **Zero-Hallucination "Number & Quote Lock" (`verifier.py`):** Every numeric claim is verified against pre-fetched official API data (World Bank v2, IMF WEO DataMapper, UN Comtrade, World Bank Pink Sheet Monthly, ECB/Frankfurter FX, US Treasury OFAC SDN, OpenSanctions) or retrieved source text; every quote must match verbatim (`12..500` chars).
- **Theme-Synced Interactive Charts:** Slim `echarts.common.min.js` loaded with `defer`, auto-synced to Light & Dark editorial themes with vertical event-date markers, 1-click **CSV download**, and 1-click **`<iframe>` embed**.
- **Data-Grounded 3-Horizon Future Impact Matrix:** Immediate (`0–30 days`), Medium-Term (`3–12 months`), and Structural (`1–5 years`) exposure + exact Watch-Triggers.
- **SSRF-Safe Live Official URL Watcher (`watcher.py`):** Globally deduplicated monitoring of government/tariff/sanctions pages with clean line-by-line diffs and strictly private subscriber destinations.
- **Resilient Persistence (`hf_sync.py`):** SQLite WAL + FTS5 with reversible migrations and private Hugging Face Dataset backup/restore guarded by integrity, shrink, and freshness checks.

## Local Development & Tests
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/uvicorn app:app --reload --port 7860
```

See [DEPLOY_PLAN.md](DEPLOY_PLAN.md) for free Hugging Face CPU Space deployment instructions.
