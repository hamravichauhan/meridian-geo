"""
Meridian — Local LLM Synthesizer (Qwen2.5-3B-Instruct-Q4_K_M via llama-cpp-python)
+ Deterministic Rule-Based Fallback + 3-Horizon Future Impact Engine.

Guardrail #1: Model download and loading run strictly asynchronously in a background
thread so FastAPI boots immediately in deterministic fallback mode and passes /health.
Every output (LLM or deterministic) is gated by `verifier.verify_dossier_payload`.
"""

import json
import os
import re
import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple

import config as _cfg
import verifier
from db import get_db_connection, init_db, utc_now_iso

_QUOTED_SPAN_RE = re.compile(r'["\u201c]([^"\u201d]{16,320})["\u201d]')
_DATE_MENTION_RE = re.compile(
    r"\b((?:202[6-9]|203\d)-\d{2}-\d{2}|"
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+202[6-9]|"
    r"Q[1-4]\s+202[6-9])\b",
    re.IGNORECASE,
)


class LocalLLMRuntime:
    """
    Manages lazy, non-blocking background download & loading of Qwen2.5-3B-Instruct-Q4_K_M
    via llama-cpp-python (~2.2 GB RAM on 2 vCPU HF Space).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._llm: Any = None
        self._status: str = "disabled" if not _cfg.LLM_ENABLED else "idle"
        self._error: str = ""
        self._loader_thread: Optional[threading.Thread] = None

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "enabled": _cfg.LLM_ENABLED,
                "status": self._status,
                "model_repo": _cfg.LLM_MODEL_REPO,
                "model_file": _cfg.LLM_MODEL_FILE,
                "ready": self._llm is not None,
                "error": self._error,
            }

    def start_background_load(self) -> None:
        """Starts asynchronous GGUF download + load without blocking caller."""
        if not _cfg.LLM_ENABLED:
            with self._lock:
                self._status = "disabled"
            return
        with self._lock:
            if self._llm is not None or (self._loader_thread and self._loader_thread.is_alive()):
                return
            self._status = "downloading"
            self._error = ""
            t = threading.Thread(target=self._load_worker, name="meridian-llm-loader", daemon=True)
            self._loader_thread = t
            t.start()

    def _load_worker(self) -> None:
        try:
            from huggingface_hub import hf_hub_download
            from llama_cpp import Llama  # type: ignore[import-not-found]
        except ImportError as exc:
            with self._lock:
                self._status = "unavailable"
                self._error = f"Optional dependency missing: {exc}"
            return

        try:
            models_dir = os.path.join(_cfg.DATA_DIR, "models")
            os.makedirs(models_dir, exist_ok=True)
            model_path = hf_hub_download(
                repo_id=_cfg.LLM_MODEL_REPO,
                filename=_cfg.LLM_MODEL_FILE,
                local_dir=models_dir,
            )
            with self._lock:
                self._status = "loading"
            n_threads = max(1, min(int(os.getenv("MERIDIAN_LLM_THREADS", "2")), 4))
            llm = Llama(
                model_path=model_path,
                n_ctx=4096,
                n_threads=n_threads,
                verbose=False,
            )
            with self._lock:
                self._llm = llm
                self._status = "ready"
        except Exception as exc:
            with self._lock:
                self._status = "unavailable"
                self._error = str(exc)[:220]

    def generate_json(self, system_prompt: str, user_prompt: str, max_tokens: int = 900) -> Optional[Dict[str, Any]]:
        """Runs local inference if model is ready; returns parsed JSON dict or None."""
        with self._lock:
            llm = self._llm
        if llm is None:
            return None
        try:
            res = llm.create_chat_completion(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.1,
                max_tokens=max_tokens,
                response_format={"type": "json_object"},
            )
            raw = str(res["choices"][0]["message"]["content"] or "").strip()
            return _extract_json_object(raw)
        except Exception:
            return None


_GLOBAL_RUNTIME = LocalLLMRuntime()


def get_llm_runtime() -> LocalLLMRuntime:
    return _GLOBAL_RUNTIME


def _extract_json_object(raw_text: str) -> Optional[Dict[str, Any]]:
    s = str(raw_text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass
    m = re.search(r"\{.*\}", s, re.DOTALL)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def build_synthesis_prompt(
    dossier: Dict[str, Any],
    articles: Sequence[Dict[str, Any]],
    facts: Sequence[Dict[str, Any]],
) -> Tuple[str, str]:
    """Builds strict context-only system & user prompts for Qwen2.5-3B."""
    system_prompt = (
        "You are Meridian, a senior geopolitical intelligence editor writing in the crisp, "
        "plain-English style of The Economist and Reuters. "
        "Output ONLY valid JSON matching the exact schema requested. "
        "HARD RULES: "
        "1) NEVER invent statistics, percentages, dollar figures, dates, or quotes. "
        "2) Cite ONLY numeric figures that appear verbatim in OFFICIAL FACTS or SOURCE ARTICLES. "
        "3) Every quote in 'quotes' MUST be copied word-for-word from SOURCE ARTICLES. "
        "4) Write short, punchy, jargon-free sentences that clearly connect cause to real-world impact. Zero fluff."
    )

    fact_lines = []
    for idx, f in enumerate(facts[:12], start=1):
        fact_lines.append(
            f"[FACT:{idx}] {f.get('metric_name')}: {f.get('metric_value')} "
            f"(Period: {f.get('period')}, Dataset: {f.get('dataset_name')})"
        )

    art_lines = []
    for idx, a in enumerate(articles[:8], start=1):
        tier_label = "TIER-1 OFFICIAL" if int(a.get("source_tier", 2)) == 1 else "TIER-2 WIRE"
        excerpt = str(a.get("body_excerpt") or a.get("summary") or "")[:600]
        art_lines.append(
            f"[SRC:{idx} | {tier_label} | {a.get('source_name')} | {str(a.get('published_at', ''))[:10]}]\n"
            f"Title: {a.get('title')}\nExcerpt: {excerpt}"
        )

    user_prompt = (
        f"DOSSIER: {dossier.get('title')} (Pillar: {dossier.get('pillar')}, Event Date: {dossier.get('event_date')})\n\n"
        f"OFFICIAL FACTS:\n" + ("\n".join(fact_lines) if fact_lines else "(None fetched yet)") + "\n\n"
        f"SOURCE ARTICLES:\n" + "\n\n".join(art_lines) + "\n\n"
        "Return JSON with keys:\n"
        '- "brief_bullets": list of exactly 4 concise neutral factual sentences\n'
        '- "confirmed": list of confirmed facts (Tier-1 official or multi-source)\n'
        '- "unverified": list of single-source or developing claims\n'
        '- "quotes": list of {"quote": "...", "speaker": "...", "source": "...", "url": "..."}\n'
        '- "impact_matrix": {\n'
        '    "immediate": ["0-30 days: ..."],\n'
        '    "medium_term": ["3-12 months: ..."],\n'
        '    "structural": ["1-5 years: ..."],\n'
        '    "watch_triggers": [{"date": "YYYY-MM-DD or Upcoming", "event": "...", "url": "..."}]\n'
        "  }"
    )
    return system_prompt, user_prompt


def _first_sentence(text: str, limit: int = 240) -> str:
    clean = " ".join(str(text or "").split()).strip()
    if not clean:
        return ""
    sent = re.split(r"(?<=[.!?])\s+", clean)[0].strip()
    if len(sent) < 20:
        sent = clean
    if len(sent) > limit:
        sent = re.sub(r"\s+\S*$", "", sent[:limit]).rstrip(".,;:") + "."
    return sent


def _extract_verbatim_quotes(articles: Sequence[Dict[str, Any]], max_quotes: int = 3) -> List[Dict[str, Any]]:
    """Deterministically extracts exact quoted sentences directly from source excerpts."""
    quotes: List[Dict[str, Any]] = []
    seen = set()
    ordered = sorted(articles, key=lambda a: (int(a.get("source_tier", 2)), str(a.get("published_at", ""))))
    for art in ordered:
        blob = f"{art.get('summary', '')} {art.get('body_excerpt', '')}"
        for m in _QUOTED_SPAN_RE.finditer(blob):
            q_text = " ".join(m.group(1).split()).strip()
            key = q_text.lower()
            if len(q_text) < 16 or key in seen:
                continue
            seen.add(key)
            quotes.append({
                "quote": q_text,
                "speaker": str(art.get("source_name") or "Primary Source"),
                "source": str(art.get("source_name") or "Wire"),
                "date": str(art.get("published_at") or "")[:10],
                "url": str(art.get("url") or ""),
            })
            if len(quotes) >= max_quotes:
                return quotes
    return quotes


def _build_deterministic_impact_matrix(
    dossier: Dict[str, Any],
    articles: Sequence[Dict[str, Any]],
    facts: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """Builds a data-grounded 3-horizon impact matrix tied strictly to real fetched facts."""
    pillar = str(dossier.get("pillar") or "trade")
    countries = []
    try:
        countries = [str(c) for c in json.loads(str(dossier.get("countries_json") or "[]"))]
    except Exception:
        pass
    country_names = [
        str(_cfg.COUNTRY_REGISTRY.get(c, {}).get("name", c)) for c in countries[:3]
    ]
    scope_label = ", ".join(country_names) if country_names else "affected economies"

    fact_refs = [
        f"{f['metric_name']} ({f['metric_value']}, {f['period']}, {f['dataset_name']})"
        for f in facts[:4]
        if f.get("metric_name") and f.get("metric_value")
    ]

    immediate: List[str] = []
    medium_term: List[str] = []
    structural: List[str] = []

    if pillar == "trade":
        immediate.append(
            f"0-30 days: Customs, freight, and bilateral trade desks covering {scope_label} face immediate tariff and compliance review risk."
        )
        if fact_refs:
            medium_term.append(f"3-12 months: Bilateral exposure is anchored by {fact_refs[0]}.")
        else:
            medium_term.append(
                f"3-12 months: Exporters in {scope_label} adjust pricing, origin routing, and order books ahead of schedule implementation."
            )
        structural.append(
            f"1-5 years: Supply-chain diversification and bilateral trade realignment across {scope_label} reshape manufacturing investment."
        )
    elif pillar == "energy":
        immediate.append(
            f"0-30 days: Spot crude, LNG cargo routing, and maritime insurance pricing respond directly to supply signals involving {scope_label}."
        )
        if fact_refs:
            medium_term.append(f"3-12 months: Energy balance sensitivity reflects {fact_refs[0]}.")
        else:
            medium_term.append(
                f"3-12 months: Refiners and utilities across {scope_label} rebalance seasonal storage and long-term LNG contracts."
            )
        structural.append(
            f"1-5 years: Strategic reserve policy, pipeline diversification, and non-fossil capacity expansion shift import dependency for {scope_label}."
        )
    elif pillar == "sanctions":
        immediate.append(
            f"0-30 days: Cross-border payment rails, correspondent banking, and FX desks screen counterparties tied to {scope_label}."
        )
        if fact_refs:
            medium_term.append(f"3-12 months: Macro and sovereign exposure tracks {fact_refs[0]}.")
        else:
            medium_term.append(
                f"3-12 months: Sovereign funding costs, reserve management, and trade settlement corridors adapt across {scope_label}."
            )
        structural.append(
            f"1-5 years: Alternative settlement rails, local-currency invoicing, and capital-flow fragmentation harden across {scope_label}."
        )
    else:  # defense
        immediate.append(
            f"0-30 days: Diplomatic channels, maritime/airspace posture, and regional risk premiums react across {scope_label}."
        )
        if fact_refs:
            medium_term.append(f"3-12 months: Defense fiscal capacity is framed by {fact_refs[0]}.")
        else:
            medium_term.append(
                f"3-12 months: Procurement timelines, alliance exercises, and export-control coordination intensify for {scope_label}."
            )
        structural.append(
            f"1-5 years: Treaty commitments, defense industrial co-production, and force-posture shifts redefine deterrence in {scope_label}."
        )

    if len(fact_refs) >= 2:
        immediate.append(f"0-30 days: Baseline macro context includes {fact_refs[1]}.")

    # Watch-triggers from explicit date mentions + Tier-1 official source URLs
    triggers: List[Dict[str, str]] = []
    seen_trig = set()
    for art in articles[:6]:
        blob = f"{art.get('title', '')} {art.get('summary', '')}"
        m = _DATE_MENTION_RE.search(blob)
        if m:
            dt_str = m.group(1)
            ev = f"Monitor scheduled milestone ({dt_str}) referenced by {art.get('source_name', 'Source')}"
            if ev not in seen_trig:
                seen_trig.add(ev)
                triggers.append({"date": dt_str, "event": ev, "url": str(art.get("url") or "")})
        elif int(art.get("source_tier", 2)) == 1:
            ev = f"Watch official updates on {art.get('source_name', 'Official Portal')}"
            if ev not in seen_trig:
                seen_trig.add(ev)
                triggers.append({"date": "Ongoing", "event": ev, "url": str(art.get("url") or "")})
        if len(triggers) >= 3:
            break

    return {
        "immediate": immediate[:2],
        "medium_term": medium_term[:2],
        "structural": structural[:2],
        "watch_triggers": triggers,
    }


def synthesize_deterministic(
    dossier: Dict[str, Any],
    articles: Sequence[Dict[str, Any]],
    facts: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Zero-latency deterministic synthesizer used when Qwen2.5-3B is disabled, loading,
    or unavailable, and as a safety backfill if LLM claims are stripped by verifier.
    """
    ordered = sorted(articles, key=lambda a: (int(a.get("source_tier", 2)), str(a.get("published_at", ""))))
    distinct_sources = {str(a.get("source_name") or "") for a in ordered if a.get("source_name")}

    brief_bullets: List[str] = []
    seen_b = set()
    for art in ordered:
        s = _first_sentence(art.get("summary") or art.get("title") or "")
        if s and s.lower()[:50] not in seen_b:
            seen_b.add(s.lower()[:50])
            brief_bullets.append(s)
        if len(brief_bullets) >= 3:
            break

    # Anchor 4th bullet in an official pre-fetched API metric if available
    for f in facts[:2]:
        if len(brief_bullets) >= 4:
            break
        line = (
            f"Official baseline ({f['dataset_name']}, {f['period']}): "
            f"{f['metric_name']} recorded at {f['metric_value']}."
        )
        brief_bullets.append(line)

    # Confirmed vs Unverified / Developing split
    confirmed: List[str] = []
    unverified: List[str] = []
    for art in ordered:
        tier = int(art.get("source_tier", 2))
        src = str(art.get("source_name") or "Wire")
        line = _first_sentence(art.get("title") or art.get("summary") or "")
        if not line:
            continue
        if tier == 1:
            confirmed.append(f"[{src}] {line}")
        elif len(distinct_sources) >= 2 and len(confirmed) < 3:
            confirmed.append(f"[Corroborated · {src}] {line}")
        else:
            unverified.append(f"[Developing · Single source: {src}] {line}")

    for f in facts[:2]:
        confirmed.append(f"[{f['dataset_name']}] {f['metric_name']}: {f['metric_value']} ({f['period']}).")

    return {
        "brief_bullets": brief_bullets[:4],
        "confirmed": confirmed[:4],
        "unverified": unverified[:3],
        "quotes": _extract_verbatim_quotes(ordered, max_quotes=3),
        "impact_matrix": _build_deterministic_impact_matrix(dossier, ordered, facts),
    }


def synthesize_dossier(
    dossier_id: int,
    *,
    db_path: str = "",
    runtime: Optional[LocalLLMRuntime] = None,
    allow_zerogpu: bool = True,
) -> Dict[str, Any]:
    """
    Synthesizes a dossier using Qwen2.5-3B (if loaded) or deterministic fallback,
    gates every quote & number through `verifier.verify_dossier_payload`, and persists to SQLite.
    """
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        d_row = conn.execute("SELECT * FROM dossiers WHERE id = ? LIMIT 1", (dossier_id,)).fetchone()
        if not d_row:
            return {"status": "not_found", "dossier_id": dossier_id}
        dossier = dict(d_row)
        articles = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM articles WHERE dossier_id = ? ORDER BY source_tier ASC, published_at ASC",
                (dossier_id,),
            ).fetchall()
        ]
        facts = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM dossier_facts WHERE dossier_id = ? ORDER BY id ASC",
                (dossier_id,),
            ).fetchall()
        ]
    finally:
        conn.close()

    rt = runtime or _GLOBAL_RUNTIME
    mode = "deterministic"
    candidate: Optional[Dict[str, Any]] = None

    if rt.status().get("ready"):
        sys_p, usr_p = build_synthesis_prompt(dossier, articles, facts)
        llm_out = rt.generate_json(sys_p, usr_p)
        if isinstance(llm_out, dict):
            candidate = llm_out
            mode = "qwen2.5-3b"
    elif allow_zerogpu:
        # Try ZeroGPU Qwen2.5-3B-Instruct for high-impact briefs on HF ZeroGPU Spaces
        try:
            import ai_analyst
            imp_score = int(dossier.get("impact_score") or 0)
            if ai_analyst.is_zerogpu_ai_enabled() and imp_score >= 60:
                sys_p, usr_p = build_synthesis_prompt(dossier, articles, facts)
                try:
                    raw_txt = ai_analyst.run_zerogpu_chat(sys_p, usr_p, max_new_tokens=720, budget_kind="background")
                except TypeError:
                    raw_txt = ai_analyst.run_zerogpu_chat(sys_p, usr_p, max_new_tokens=720)
                llm_out = _extract_json_object(raw_txt or "")
                if isinstance(llm_out, dict):
                    candidate = llm_out
                    mode = "qwen3-4b"
        except Exception:
            pass

    det_fallback = synthesize_deterministic(dossier, articles, facts)
    if candidate is None:
        candidate = det_fallback

    verified, ver_status, ver_stats = verifier.verify_dossier_payload(
        candidate,
        facts,
        articles,
        dossier_id=dossier_id,
        db_path=db_path,
    )

    # Safety backfill: if LLM bullets were stripped down below 2, pad from deterministic verified bullets
    if mode in ("qwen3-4b", "qwen2.5-3b") and len(verified["brief_bullets"]) < 2:
        det_verified, _, _ = verifier.verify_dossier_payload(det_fallback, facts, articles)
        for b in det_verified["brief_bullets"]:
            if b not in verified["brief_bullets"]:
                verified["brief_bullets"].append(b)
            if len(verified["brief_bullets"]) >= 4:
                break
        if not verified["impact_matrix"]["immediate"]:
            verified["impact_matrix"] = det_verified["impact_matrix"]

    now_iso = utc_now_iso()
    conn = get_db_connection(db_path)
    try:
        conn.execute(
            """
            UPDATE dossiers
            SET brief_bullets_json = ?,
                confirmed_json = ?,
                unverified_json = ?,
                quotes_json = ?,
                impact_matrix_json = ?,
                synthesis_mode = ?,
                verification_status = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                json.dumps(verified["brief_bullets"]),
                json.dumps(verified["confirmed"]),
                json.dumps(verified["unverified"]),
                json.dumps(verified["quotes"]),
                json.dumps(verified["impact_matrix"]),
                mode,
                ver_status,
                now_iso,
                dossier_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "status": "ok",
        "dossier_id": dossier_id,
        "synthesis_mode": mode,
        "verification_status": ver_status,
        "verifier_stats": ver_stats,
    }
