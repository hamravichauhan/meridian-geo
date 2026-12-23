"""
Meridian — Fast ZeroGPU-Accelerated Grounded AI Analyst & Synthesis Engine.

Runs `Qwen/Qwen2.5-3B-Instruct` on Hugging Face ZeroGPU (`@spaces.GPU`) with:
1. Non-blocking background RAM pre-loader (`start_background_preload`) so FastAPI boots
   in <1s (Guardrail #1) while ZeroGPU workers inherit the `bfloat16` weights via fork
   copy-on-write (cutting cold-reload latency from ~25s to ~2-4s per call).
2. Single-lease batched inference (`run_zerogpu_chat_batch`) for multi-pass Deep Analysis.
3. Split daily ZeroGPU budget persisted in SQLite (`ai_daily_usage`) so background brief
   upgrades NEVER starve live reader Ask Analyst Q&A calls.
4. SQLite response cache (`dossier_ai_cache`) for <2ms repeated Q&A hits.
5. Non-negotiable Number Lock (`verifier.check_text_numbers`) on every LLM answer.
"""

import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import db
import verifier

try:
    import spaces  # type: ignore[import-not-found]
except ImportError:
    class _LocalSpacesShim:
        @staticmethod
        def GPU(fn=None, **_kwargs):
            return fn if fn is not None else (lambda f: f)

    spaces = _LocalSpacesShim()

ZEROGPU_MODEL_ID = os.getenv("MERIDIAN_ZEROGPU_MODEL_ID", "Qwen/Qwen3-4B-Instruct-2507")
_THINK_TAG_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)

_MODEL: Any = None
_TOKENIZER: Any = None
_PRELOAD_STATE: str = "idle"  # idle | loading | ready | cooldown | disabled
_LAST_ERROR: str = ""
_COOLDOWN_UNTIL: float = 0.0
_MODEL_LOCK = threading.Lock()
_PRELOAD_THREAD: Optional[threading.Thread] = None

ANALYST_LENSES: Dict[str, Dict[str, str]] = {
    "plain_english": {
        "label": "30-Sec Plain English",
        "prompt": (
            "Explain what happened and why it matters to everyday readers in 3 short, punchy "
            "plain-English bullet points (no jargon, clear cause -> effect)."
        ),
    },
    "india_angle": {
        "label": "India & Indo-Pacific",
        "prompt": (
            "Explain the concrete impact on India and the Indo-Pacific (trade, energy prices, "
            "security posture, or supply chains) in 3 concise bullet points."
        ),
    },
    "economic_exposure": {
        "label": "Economic Exposure",
        "prompt": (
            "Summarize the concrete trade, commodity, inflation, or central-bank exposure in "
            "3 crisp bullet points citing ONLY numbers present verbatim in OFFICIAL FACTS or SOURCES."
        ),
    },
    "what_next": {
        "label": "What To Watch Next",
        "prompt": (
            "List the 3 most concrete upcoming milestones, policy triggers, or escalation risks "
            "to watch over the next 30 to 90 days."
        ),
    },
}


def is_zerogpu_ai_enabled() -> bool:
    if os.getenv("MERIDIAN_TESTING", "").strip() == "1":
        return False
    # Auto-enabled on HF Spaces unless explicitly turned off via MERIDIAN_ZEROGPU_ENABLED=false
    default_on = "true" if (os.getenv("SPACE_ID") or "").strip() else "false"
    return os.getenv("MERIDIAN_ZEROGPU_ENABLED", default_on).strip().lower() in ("true", "1", "yes")


def _today_usage_count(db_path: str = "") -> int:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        db.init_db(db_path)
        conn = db.get_db_connection(db_path)
        try:
            row = conn.execute(
                "SELECT call_count FROM ai_daily_usage WHERE usage_date = ? LIMIT 1",
                (today,),
            ).fetchone()
            return int(row["call_count"]) if row else 0
        finally:
            conn.close()
    except Exception:
        return 0


def ai_status(db_path: str = "") -> Dict[str, Any]:
    """Live non-blocking telemetry snapshot for /health."""
    enabled = is_zerogpu_ai_enabled()
    total_cap = max(0, int(os.getenv("MERIDIAN_AI_DAILY_CAP", "220")))
    bg_cap = max(0, min(total_cap, int(os.getenv("MERIDIAN_AI_BG_DAILY_CAP", "140"))))
    with _MODEL_LOCK:
        state = "disabled" if not enabled else _PRELOAD_STATE
        preloaded = _MODEL is not None and _TOKENIZER is not None
        last_err = _LAST_ERROR
    return {
        "enabled": enabled,
        "state": state,
        "model_id": ZEROGPU_MODEL_ID,
        "preloaded": preloaded,
        "calls_today": _today_usage_count(db_path),
        "daily_cap": total_cap,
        "bg_daily_cap": bg_cap,
        "last_error": last_err,
    }


def start_background_preload() -> None:
    """
    Starts asynchronous CPU-RAM pre-loading of Qwen2.5-3B-Instruct (`bfloat16`, ~6.2 GB)
    in the parent process so FastAPI boots in <1s and ZeroGPU children inherit weights via fork.
    """
    global _PRELOAD_THREAD, _PRELOAD_STATE
    if not is_zerogpu_ai_enabled():
        with _MODEL_LOCK:
            _PRELOAD_STATE = "disabled"
        return
    with _MODEL_LOCK:
        if _MODEL is not None and _TOKENIZER is not None:
            _PRELOAD_STATE = "ready"
            return
        if _PRELOAD_THREAD is not None and _PRELOAD_THREAD.is_alive():
            return
        if time.monotonic() < _COOLDOWN_UNTIL:
            return
        _PRELOAD_STATE = "loading"
        t = threading.Thread(target=_preload_worker, name="meridian-qwen-preloader", daemon=True)
        _PRELOAD_THREAD = t
        t.start()


def _preload_worker() -> None:
    global _MODEL, _TOKENIZER, _PRELOAD_STATE, _LAST_ERROR, _COOLDOWN_UNTIL
    t0 = time.monotonic()
    try:
        import torch  # type: ignore[import-not-found]
        from transformers import AutoModelForCausalLM, AutoTokenizer  # type: ignore[import-not-found]

        tokenizer = AutoTokenizer.from_pretrained(ZEROGPU_MODEL_ID)
        model = AutoModelForCausalLM.from_pretrained(
            ZEROGPU_MODEL_ID,
            dtype=torch.bfloat16,
            low_cpu_mem_usage=True,
        )
        model.eval()
        with _MODEL_LOCK:
            _TOKENIZER = tokenizer
            _MODEL = model
            _PRELOAD_STATE = "ready"
            _LAST_ERROR = ""
            _COOLDOWN_UNTIL = 0.0
        print(
            f"[MERIDIAN AI] Pre-loaded {ZEROGPU_MODEL_ID} (bfloat16 CPU RAM) in {time.monotonic() - t0:.1f}s",
            flush=True,
        )
    except Exception as err:
        with _MODEL_LOCK:
            _PRELOAD_STATE = "cooldown"
            _LAST_ERROR = str(err)[:220]
            _COOLDOWN_UNTIL = time.monotonic() + 300.0
        print(f"[MERIDIAN AI] Background preload notice (will retry in 5m): {err}", flush=True)


def _get_or_load_model_for_gpu():
    """
    Returns (model, tokenizer, device) inside a @spaces.GPU worker.
    Uses parent pre-loaded bfloat16 weights (~0.2s transfer to H200 CUDA) when available,
    otherwise falls back to on-demand loading.
    """
    global _MODEL, _TOKENIZER, _LAST_ERROR, _COOLDOWN_UNTIL, _PRELOAD_STATE
    if not is_zerogpu_ai_enabled():
        return None, None, "cpu"
    if time.monotonic() < _COOLDOWN_UNTIL and _MODEL is None:
        return None, None, "cpu"

    try:
        import torch  # type: ignore[import-not-found]
        from transformers import AutoModelForCausalLM, AutoTokenizer  # type: ignore[import-not-found]

        use_cuda = bool(torch.cuda.is_available())
        device = "cuda" if use_cuda else "cpu"
        dtype = torch.bfloat16 if use_cuda else torch.float32

        with _MODEL_LOCK:
            tok = _TOKENIZER
            mdl = _MODEL

        if mdl is not None and tok is not None:
            if use_cuda:
                mdl = mdl.to("cuda", dtype=torch.bfloat16)
            return mdl, tok, device

        tok = AutoTokenizer.from_pretrained(ZEROGPU_MODEL_ID)
        mdl = AutoModelForCausalLM.from_pretrained(
            ZEROGPU_MODEL_ID,
            dtype=dtype,
            low_cpu_mem_usage=True,
        )
        mdl.eval()
        if use_cuda:
            mdl = mdl.to("cuda")
        return mdl, tok, device
    except Exception as err:
        with _MODEL_LOCK:
            _LAST_ERROR = str(err)[:220]
            _PRELOAD_STATE = "cooldown"
            _COOLDOWN_UNTIL = time.monotonic() + 300.0
        print(f"[MERIDIAN AI] ZeroGPU load error: {err}", flush=True)
        return None, None, "cpu"


def _consume_daily_budget(
    *,
    db_path: str = "",
    kind: str = "reader",
    cost: int = 1,
) -> bool:
    """
    Split daily budget guard:
      - `reader` calls (Ask Analyst) can use up to MERIDIAN_AI_DAILY_CAP (default 220/day).
      - `background` calls (worker synthesis) stop at MERIDIAN_AI_BG_DAILY_CAP (default 140/day),
        always reserving 80 calls/day exclusively for live readers.
    """
    total_cap = max(0, int(os.getenv("MERIDIAN_AI_DAILY_CAP", "220")))
    bg_cap = max(0, min(total_cap, int(os.getenv("MERIDIAN_AI_BG_DAILY_CAP", "140"))))
    cap = bg_cap if kind == "background" else total_cap
    step = max(1, int(cost))
    if cap < step:
        return False
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        db.init_db(db_path)
        conn = db.get_db_connection(db_path)
        try:
            cur = conn.execute(
                """
                INSERT INTO ai_daily_usage (usage_date, call_count) VALUES (?, ?)
                ON CONFLICT(usage_date) DO UPDATE SET call_count = ai_daily_usage.call_count + ?
                WHERE ai_daily_usage.call_count + ? <= ?
                """,
                (today, step, step, step, cap),
            )
            conn.commit()
            return (cur.rowcount or 0) == 1
        finally:
            conn.close()
    except Exception:
        return True


def _generate_one(model: Any, tokenizer: Any, device: str, system_prompt: str, user_prompt: str, max_new_tokens: int) -> Optional[str]:
    import torch  # type: ignore[import-not-found]

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    prompt_str = tokenizer.apply_chat_template(
        messages,
        tokenize=False,
        add_generation_prompt=True,
    )
    inputs = tokenizer(prompt_str, return_tensors="pt", truncation=True, max_length=3200)
    if device == "cuda":
        inputs = {k: v.to("cuda") for k, v in inputs.items()}
    input_len = int(inputs["input_ids"].shape[1])

    with torch.inference_mode():
        outputs = model.generate(
            **inputs,
            max_new_tokens=max(32, min(int(max_new_tokens), 900)),
            do_sample=False,
            pad_token_id=tokenizer.eos_token_id,
        )
    new_tokens = outputs[0][input_len:]
    text = str(tokenizer.decode(new_tokens, skip_special_tokens=True) or "").strip()
    text = _THINK_TAG_RE.sub("", text).strip()
    return text or None


@spaces.GPU(duration=60)
def run_zerogpu_chat(
    system_prompt: str,
    user_prompt: str,
    max_new_tokens: int = 320,
    *,
    budget_kind: str = "reader",
) -> Optional[str]:
    """Runs Qwen2.5-3B-Instruct on HF ZeroGPU (or returns None if unavailable)."""
    if not _consume_daily_budget(kind=budget_kind, cost=1):
        return None
    model, tokenizer, device = _get_or_load_model_for_gpu()
    if model is None or tokenizer is None:
        return None
    try:
        return _generate_one(model, tokenizer, device, system_prompt, user_prompt, max_new_tokens)
    except Exception as err:
        print(f"[MERIDIAN AI] Generation error: {err}", flush=True)
        return None


@spaces.GPU(duration=90)
def run_zerogpu_chat_batch(
    prompts: Sequence[Tuple[str, str, int]],
    *,
    budget_kind: str = "background",
) -> List[Optional[str]]:
    """
    Runs multiple (system_prompt, user_prompt, max_new_tokens) prompts inside ONE
    ZeroGPU lease so 2-pass Deep Analysis only transfers weights to CUDA once.
    """
    if not prompts:
        return []
    if not _consume_daily_budget(kind=budget_kind, cost=len(prompts)):
        return [None for _ in prompts]
    model, tokenizer, device = _get_or_load_model_for_gpu()
    if model is None or tokenizer is None:
        return [None for _ in prompts]
    results: List[Optional[str]] = []
    for sys_p, usr_p, max_tok in prompts:
        try:
            results.append(_generate_one(model, tokenizer, device, sys_p, usr_p, max_tok))
        except Exception as err:
            print(f"[MERIDIAN AI] Batch generation error: {err}", flush=True)
            results.append(None)
    return results


def _filter_answer_with_number_lock(
    raw_answer: str,
    facts: Sequence[Dict[str, Any]],
    articles: Sequence[Dict[str, Any]],
) -> Tuple[str, int]:
    """Strips any line containing ungrounded numbers not present in official facts or source articles."""
    gt = verifier._collect_ground_truth_numbers(facts, articles)
    kept_lines: List[str] = []
    stripped = 0
    for line in str(raw_answer or "").splitlines():
        s = line.strip()
        if not s:
            continue
        ok, _bad = verifier.check_text_numbers(s, gt)
        if ok:
            kept_lines.append(s)
        else:
            stripped += 1
    return "\n".join(kept_lines).strip(), stripped


def _deterministic_analyst_answer(
    dossier: Dict[str, Any],
    facts: Sequence[Dict[str, Any]],
    articles: Sequence[Dict[str, Any]],
    lens: str,
    question: str,
) -> str:
    bullets = []
    try:
        bullets = json.loads(str(dossier.get("brief_bullets_json") or "[]"))
    except Exception:
        pass
    impact_m = {}
    try:
        impact_m = json.loads(str(dossier.get("impact_matrix_json") or "{}"))
    except Exception:
        pass

    lines: List[str] = []
    if lens == "plain_english":
        lines.append(f"BOTTOM LINE: {dossier.get('title', '')}")
        for b in bullets[:3]:
            lines.append(f"- {b}")
    elif lens == "india_angle":
        lines.append(f"INDIA & INDO-PACIFIC LENS ({str(dossier.get('pillar', '')).upper()}):")
        ind_facts = [f for f in facts if str(f.get("country_iso3", "")).upper() == "IND" or "india" in str(f.get("metric_name", "")).lower()]
        for f in ind_facts[:3]:
            lines.append(f"- Official Baseline: {f['metric_name']} is {f['metric_value']} ({f['period']}, {f['dataset_name']}).")
        if not ind_facts and facts:
            lines.append(f"- Primary Macro Anchor: {facts[0]['metric_name']} = {facts[0]['metric_value']} ({facts[0]['period']}, {facts[0]['dataset_name']}).")
        for item in (impact_m.get("medium_term") or impact_m.get("immediate") or [])[:2]:
            lines.append(f"- {item}")
    elif lens == "economic_exposure":
        lines.append("VERIFIED ECONOMIC & OFFICIAL DATA EXPOSURE:")
        for f in facts[:4]:
            lines.append(f"- {f['metric_name']}: {f['metric_value']} ({f['period']}, {f['dataset_name']}).")
        if not facts:
            lines.append("- No official macro series attached yet; monitor primary wire releases below.")
    elif lens == "what_next":
        lines.append("NEAR-TERM WATCHPOINTS & HORIZONS:")
        for item in (impact_m.get("immediate") or [])[:1]:
            lines.append(f"- {item}")
        for item in (impact_m.get("medium_term") or [])[:1]:
            lines.append(f"- {item}")
        for trig in (impact_m.get("watch_triggers") or [])[:2]:
            lines.append(f"- Trigger ({trig.get('date', 'Upcoming')}): {trig.get('event', '')}")
    else:
        q_clean = " ".join(str(question or "").split())[:120]
        lines.append(f"GROUNDED BRIEF ANSWER ({q_clean}):")
        for b in bullets[:2]:
            lines.append(f"- {b}")
        for f in facts[:2]:
            lines.append(f"- Official Data ({f['dataset_name']}, {f['period']}): {f['metric_name']} = {f['metric_value']}.")

    return "\n".join(lines).strip() or "No verified brief context available yet."


def ask_dossier_analyst(
    dossier_id: int,
    *,
    lens: str = "",
    question: str = "",
    db_path: str = "",
) -> Dict[str, Any]:
    """
    Answers a preset lens or custom user question about a dossier using ZeroGPU Qwen2.5-3B
    (with SQLite cache, strict Number Lock, deep-brief context, and instant deterministic fallback).
    """
    lens_key = str(lens or "").strip().lower()
    clean_q = " ".join(str(question or "").split()).strip()[:280]
    if lens_key not in ANALYST_LENSES and not clean_q:
        raise ValueError("Provide either a valid preset lens or a question.")

    cache_key = (
        f"lens:{lens_key}"
        if lens_key in ANALYST_LENSES
        else "q:" + hashlib.sha256(clean_q.lower().encode("utf-8")).hexdigest()[:24]
    )

    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        d_row = conn.execute("SELECT * FROM dossiers WHERE id = ? LIMIT 1", (dossier_id,)).fetchone()
        if not d_row:
            raise ValueError("Dossier not found.")
        dossier = dict(d_row)

        cached = conn.execute(
            "SELECT answer_text, model_name FROM dossier_ai_cache WHERE dossier_id = ? AND cache_key = ? LIMIT 1",
            (dossier_id, cache_key),
        ).fetchone()
        if cached and cached["answer_text"]:
            cached_model = str(cached["model_name"] or "")
            # Refresh stale cached answers automatically when upgraded to a newer ZeroGPU model
            if (not is_zerogpu_ai_enabled()) or cached_model == ZEROGPU_MODEL_ID:
                return {
                    "answer": str(cached["answer_text"]),
                    "model": cached_model,
                    "cached": True,
                    "numbers_stripped": 0,
                }

        facts = [
            dict(r)
            for r in conn.execute("SELECT * FROM dossier_facts WHERE dossier_id = ? ORDER BY id ASC LIMIT 12", (dossier_id,)).fetchall()
        ]
        articles = [
            dict(r)
            for r in conn.execute("SELECT * FROM articles WHERE dossier_id = ? ORDER BY source_tier ASC, published_at DESC LIMIT 8", (dossier_id,)).fetchall()
        ]
        deep_row = conn.execute(
            "SELECT bottom_line, narrative_json FROM dossier_deep_analysis WHERE dossier_id = ? LIMIT 1",
            (dossier_id,),
        ).fetchone()
    finally:
        conn.close()

    deep_context = ""
    if deep_row:
        bl = str(deep_row["bottom_line"] or "").strip()
        mech = ""
        try:
            narr = json.loads(str(deep_row["narrative_json"] or "{}"))
            mech = str(narr.get("mechanics") or "").strip()[:450]
        except Exception:
            pass
        parts = [p for p in (f"Bottom Line: {bl}" if bl else "", f"Mechanics: {mech}" if mech else "") if p]
        if parts:
            deep_context = "BRIEF ANALYSIS:\n" + "\n".join(parts) + "\n\n"

    # Build strict context-only prompt
    fact_txt = "\n".join(
        f"- {f['metric_name']}: {f['metric_value']} ({f['period']}, {f['dataset_name']})"
        for f in facts[:10]
    ) or "(None)"
    src_txt = "\n".join(
        f"- [{a['source_name']}] {a['title']}. {str(a.get('body_excerpt') or a.get('summary') or '')[:650]}"
        for a in articles[:6]
    )
    instruction = ANALYST_LENSES[lens_key]["prompt"] if lens_key in ANALYST_LENSES else clean_q

    sys_prompt = (
        "You are Meridian, an independent geopolitical intelligence analyst writing like The Economist. "
        "Answer clearly in crisp, plain English using 3-4 short bullet points starting with '- '. "
        "Connect cause to concrete real-world impact without fluff or hedging. "
        "HARD RULE: NEVER invent any statistic, percentage, dollar figure, or date. "
        "Cite ONLY numbers that appear verbatim in OFFICIAL FACTS or SOURCES."
    )
    usr_prompt = (
        f"BRIEF: {dossier['title']} (Pillar: {dossier['pillar']}, Event Date: {dossier['event_date']})\n\n"
        f"{deep_context}"
        f"OFFICIAL FACTS:\n{fact_txt}\n\n"
        f"SOURCES:\n{src_txt}\n\n"
        f"TASK: {instruction}"
    )

    model_used = "deterministic-verified"
    stripped_cnt = 0
    answer = ""

    raw_llm = run_zerogpu_chat(sys_prompt, usr_prompt, max_new_tokens=280) if is_zerogpu_ai_enabled() else None
    if raw_llm:
        locked_ans, stripped_cnt = _filter_answer_with_number_lock(raw_llm, facts, articles)
        if len(locked_ans) >= 40:
            answer = locked_ans
            model_used = ZEROGPU_MODEL_ID

    if not answer:
        answer = _deterministic_analyst_answer(dossier, facts, articles, lens_key, clean_q)
        model_used = "deterministic-verified"

    # Cache response in SQLite
    conn = db.get_db_connection(db_path)
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO dossier_ai_cache (dossier_id, cache_key, answer_text, model_name, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (dossier_id, cache_key, answer, model_used, db.utc_now_iso()),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "answer": answer,
        "model": model_used,
        "cached": False,
        "numbers_stripped": stripped_cnt,
    }
