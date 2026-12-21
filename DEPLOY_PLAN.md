# Meridian — Free Hugging Face 16 GB CPU Space Deployment Plan (\$0/month)

## 1. Architecture & Resource Budget
- **Host:** Hugging Face Spaces — **Docker SDK**, **CPU Basic (Free: 2 vCPUs, 16 GB RAM, \$0/mo)**.
- **Port:** `7860` (standard HF Spaces port), single Uvicorn worker (`--workers 1`) so SQLite WAL writes and the background `MeridianWorker` stay serialized cleanly.
- **Startup Guarantee (Guardrail #1):** FastAPI boots immediately in deterministic fallback mode and serves `GET /health` (`200 OK`) within ~2 seconds. RSS harvesting, official API fetching, and optional `Qwen2.5-3B-Instruct-Q4_K_M` GGUF download/loading run strictly asynchronously in background threads so HF Space startup never times out.
- **Peak Memory Footprint:** ~3.2 GB RAM with `Qwen2.5-3B-Instruct-Q4_K_M` enabled (~350 MB in deterministic-only mode), leaving >12 GB headroom.

---

## 2. Mandatory Privacy Requirement for Persistence (Guardrail #2)
Because `watch_subscriptions.destination` stores private subscriber alert destinations (Telegram Chat IDs / email addresses), **your Hugging Face backup Dataset repository MUST be set to `Private`**.
- `hf_sync.py` enforces `private=True` when auto-creating the repo, and never exposes `destination` in any public route, API response, or log.
- **NEVER** point `MERIDIAN_HF_DATASET_REPO` at a public Hugging Face dataset.

---

## 3. Step-by-Step Deployment

### Step 1: Create a Private Backup Dataset on Hugging Face
1. Go to https://huggingface.co/new-dataset
2. Name it e.g. `<your-username>/meridian-vault`
3. Visibility: **Private** (Mandatory!)
4. Create a write-scoped Access Token at https://huggingface.co/settings/tokens (`Write` permission on the dataset repo).

### Step 2: Create the Free Docker Space
1. Go to https://huggingface.co/new-space
2. Choose **Space SDK: Docker** (Blank template), **Hardware: CPU basic (2 vCPU · 16 GB · Free)**.
3. Link or push this GitHub repo (`https://github.com/hamravichauhan/GEOPOLICTIC.git`) to the Space.

### Step 3: Configure Space Secrets & Variables
In your Space's **Settings → Variables and secrets**, add:

| Name | Type | Example / Default | Purpose |
| :--- | :--- | :--- | :--- |
| `HF_TOKEN` | **Secret** | `hf_...` | Authenticates private SQLite backup/restore (`hf_sync.py`). |
| `MERIDIAN_HF_DATASET_REPO` | **Variable** | `<user>/meridian-vault` | Private HF Dataset repo storing `meridian.db`, `meridian_prev.db`, `meridian_weekly.db`. |
| `MERIDIAN_LLM_ENABLED` | **Variable** | `true` *(or `false`)* | Enables async background loading of `Qwen2.5-3B-Instruct-Q4_K_M` (~2.2 GB RAM). |
| `TELEGRAM_BOT_TOKEN` | **Secret** *(optional)* | `123456:ABC...` | Enables private Telegram alerts when watched official URLs change. |
| `ENV` | **Variable** | `production` | Enforces strict HTTPS and fail-closed DNS in the SSRF guard. |

### Step 4: Verify Post-Deploy Health
1. Open `https://<your-space>.hf.space/health`:
   - Confirm `status: "ok"`, `worker.worker_running: true`, and `worker.llm.status` (`downloading` → `loading` → `ready`, or `disabled`).
2. Visit `/` — after the first 15-minute (or initial 3-second) worker cycle, clustered geopolitical briefs, official Fact Sheets, and theme-synced ECharts appear automatically.
3. Visit `/watcher` — test adding a public HTTPS official URL (e.g. `https://www.wto.org/english/news_e/news_e.htm`) and confirm private/loopback URLs return `400`.

---

## 4. Backup, Restore & Disaster Recovery
- **On Boot:** `app.py` calls `hf_sync.restore_db_from_hf(only_if_missing=True)` before initializing tables, restoring the latest integrity-checked snapshot from your private HF Dataset if the ephemeral Space container restarted cleanly.
- **Freshness & Shrink Guards:**
  - `hf_sync.py` will **never** overwrite a newer or richer local DB with an older snapshot.
  - `hf_sync.py` will **never** upload an empty or >50%-shrunk local DB over a populated remote backup.
  - Rolling generations (`meridian.db`, `meridian_prev.db`, `meridian_weekly.db`) are maintained automatically.
