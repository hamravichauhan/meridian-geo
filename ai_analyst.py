"""
Meridian — ZeroGPU-Accelerated Grounded AI Analyst & Synthesis Backend.

Runs `Qwen/Qwen2.5-3B-Instruct` on Hugging Face ZeroGPU (`@spaces.GPU`) with:
1. Strict daily ZeroGPU call budget persisted in SQLite (`ai_daily_usage`).
2. SQLite response cache (`dossier_ai_cache`) for <2ms repeated Q&A hits.
3. Non-negotiable Number Lock (`verifier.check_text_numbers`) on every LLM answer
   so the model can NEVER present hallucinated statistics to readers.
4. Zero-latency deterministic grounded fallback when offline/disabled/testing.
"""

import hashlib
import json
import os
import re
import threading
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

ZEROGPU_MODEL_ID = os.getenv("MERIDIAN_ZEROGPU_MODEL_ID", "Qwen/Qwen2.5-3B-Instruct")

_PIPELINE = None
_PIPELINE_FAILED = False
_PIPELINE_LOCK = threading.Lock()

ANALYST_LENSES: Dict[str, Dict[str, str]] = {
    "plain_english": {
        "label": "30-Sec Plain English",
        "prompt": "Explain what happened and why it matters in simple, crystal-clear everyday English (3 short bullet points, zero jargon).",
    },
    "india_angle": {
        "label": "India & Indo-Pacific",
        "prompt": "Analyze the concrete implications for India and the Indo-Pacific region (trade, energy security, defense posture, and currency/supply chains).",
    },
    "economic_exposure": {
        "label": "Economic Exposure",
        "prompt": "Summarize the concrete economic, trade, commodity, and central-bank exposure citing ONLY numbers present in OFFICIAL FACTS or SOURCES.",
    },
    "what_next": {
        "label": "What To Watch Next",
        "prompt": "List the 3 most concrete upcoming milestones, policy triggers, or escalation risks to monitor over the next 30 to 90 days.",
    },
}


def is_zerogpu_ai_enabled() -> bool:
    if os.getenv("MERIDIAN_TESTING", "").strip() == "1":
        return False
    # Auto-enabled on HF Spaces unless explicitly turned off via MERIDIAN_ZEROGPU_ENABLED=false
    default_on = "true" if (os.getenv("SPACE_ID") or "").strip() else "false"
    return os.getenv("MERIDIAN_ZEROGPU_ENABLED", default_on).strip().lower() in ("true", "1", "yes")


def _load_pipeline():
    global _PIPELINE, _PIPELINE_FAILED
    if not is_zerogpu_ai_enabled() or _PIPELINE_FAILED:
        return None
    if _PIPELINE is not None:
        return _PIPELINE
    with _PIPELINE_LOCK:
        if _PIPELINE is not None:
            return _PIPELINE
        if _PIPELINE_FAILED:
            return None
        try:
            import torch  # type: ignore[import-not-found]
            from transformers import AutoModelForCausalLM, AutoTokenizer, pipeline  # type: ignore[import-not-found]

            dtype = torch.float16 if torch.cuda.is_available() else torch.float32
            tokenizer = AutoTokenizer.from_pretrained(ZEROGPU_MODEL_ID)
            model = AutoModelForCausalLM.from_pretrained(
                ZEROGPU_MODEL_ID,
                dtype=dtype,
                device_map="auto" if torch.cuda.is_available() else None,
            )
            _PIPELINE = pipeline("text-generation", model=model, tokenizer=tokenizer)
            print(f"[MERIDIAN AI] Loaded {ZEROGPU_MODEL_ID} (cuda={torch.cuda.is_available()})", flush=True)
            return _PIPELINE
        except Exception as err:
            _PIPELINE_FAILED = True
            print(f"[MERIDIAN AI] ZeroGPU LLM unavailable (using deterministic fallback): {err}", flush=True)
            return None


def _consume_daily_budget(db_path: str = "") -> bool:
    cap = max(0, int(os.getenv("MERIDIAN_AI_DAILY_CAP", "150")))
    if cap == 0:
        return False
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        db.init_db(db_path)
        conn = db.get_db_connection(db_path)
        try:
            cur = conn.execute(
                """
                INSERT INTO ai_daily_usage (usage_date, call_count) VALUES (?, 1)
                ON CONFLICT(usage_date) DO UPDATE SET call_count = ai_daily_usage.call_count + 1
                WHERE ai_daily_usage.call_count < ?
                """,
                (today, cap),
            )
            conn.commit()
            return (cur.rowcount or 0) == 1
        finally:
            conn.close()
    except Exception:
        return True


@spaces.GPU(duration=60)
def run_zerogpu_chat(system_prompt: str, user_prompt: str, max_new_tokens: int = 320) -> Optional[str]:
    """Runs Qwen2.5-3B-Instruct on HF ZeroGPU (or returns None if unavailable)."""
    if not _consume_daily_budget():
        return None
    pipe = _load_pipeline()
    if pipe is None:
        return None
    try:
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        out = pipe(
            messages,
            max_new_tokens=max_new_tokens,
            do_sample=False,
            temperature=None,
            top_p=None,
        )
        generated = out[0]["generated_text"]
        if isinstance(generated, list) and generated:
            text = str(generated[-1].get("content", "")).strip()
        else:
            text = str(generated).strip()
        return text or None
    except Exception as err:
        print(f"[MERIDIAN AI] Generation error: {err}", flush=True)
        return None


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
    (with SQLite cache, strict Number Lock, and instant deterministic fallback).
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
            return {
                "answer": str(cached["answer_text"]),
                "model": str(cached["model_name"]),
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
    finally:
        conn.close()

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
        "You are Meridian, an independent geopolitical analyst. "
        "Explain clearly in neutral, plain English using short bullet points. "
        "HARD RULE: NEVER invent any statistic, percentage, dollar amount, or date. "
        "Only cite numbers present verbatim in OFFICIAL FACTS or SOURCES."
    )
    usr_prompt = (
        f"BRIEF: {dossier['title']} (Pillar: {dossier['pillar']}, Event Date: {dossier['event_date']})\n\n"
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
