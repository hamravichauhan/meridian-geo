"""
Meridian — Zero-Hallucination Deterministic "Number & Quote Lock" Post-Verifier.

Every LLM or synthesized output MUST pass through this gate before publication:
1. Verbatim Quote Lock: every quoted string must appear verbatim (whitespace-normalized,
   12..500 chars) in a retrieved article for that dossier, else stripped and logged.
2. Numeric Lock: every numeric figure in prose must match either a pre-fetched
   official API `dossier_facts.raw_value` (allowing unit scaling & standard rounding)
   OR a number present verbatim in the retrieved source articles, else the ungrounded
   bullet/item is stripped and logged to `verification_audit`.
"""

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from db import get_db_connection, init_db, utc_now_iso

_SCALE_MAP = {
    "t": 1e12,
    "tn": 1e12,
    "trillion": 1e12,
    "b": 1e9,
    "bn": 1e9,
    "billion": 1e9,
    "m": 1e6,
    "mn": 1e6,
    "million": 1e6,
    "k": 1e3,
    "thousand": 1e3,
}

# Structural phrases that contain numbers but are NOT statistical claims
_SAFE_STRUCTURAL_RE = re.compile(
    r"\b(?:0\s*[-–]\s*30\s*days|3\s*[-–]\s*12\s*months|1\s*[-–]\s*5\s*years|"
    r"q[1-4]\s*20\d{2}|\[fact:\d+\]|tier[- ]?[12]|g(?:7|20))\b",
    re.IGNORECASE,
)

# ISO dates (2026-12-21) and standalone calendar years (1990..2035)
_ISO_DATE_RE = re.compile(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b")

# Numeric claims: optional currency prefix, number with commas/decimals, optional scale or %
_NUMERIC_TOKEN_RE = re.compile(
    r"(?:(?:US|EU|UK)?[$€£¥₹]\s*)?"
    r"(-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?)"
    r"(?:\s*(%|(?:percent|trillion|billion|million|thousand|tn|bn|mn|t|b|m|k)\b))?",
    re.IGNORECASE,
)


def _norm_ws(s: str) -> str:
    txt = str(s or "")
    txt = txt.replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
    return " ".join(txt.split()).strip()


def verify_verbatim_quote(
    quote: str,
    articles: Sequence[Dict[str, Any]],
) -> Tuple[bool, str, str]:
    """
    Returns (is_valid, matched_source_url, reason).
    Strict verbatim substring check (12..500 chars) against retrieved article text.
    """
    q = _norm_ws(quote).strip('"\'')
    if len(q) < 12:
        return False, "", "quote_too_short"
    if len(q) > 500:
        return False, "", "quote_too_long"

    q_low = q.lower()
    for art in articles:
        hay = _norm_ws(
            f"{art.get('title', '')} {art.get('summary', '')} {art.get('body_excerpt', '')}"
        ).lower()
        if q_low in hay:
            return True, str(art.get("url") or ""), "matched_verbatim"
    return False, "", "quote_not_found_in_sources"


def extract_numeric_tokens(text: str) -> List[Tuple[str, float, Optional[float]]]:
    """
    Extracts numeric claims from prose as (raw_match, base_float, scaled_float_or_None).
    Strips structural horizon labels (0-30 days, 3-12 months, 1-5 years), ISO dates,
    and standalone calendar years (1990..2035) so date references are not false positives.
    """
    cleaned = _SAFE_STRUCTURAL_RE.sub(" ", str(text or ""))
    cleaned = _ISO_DATE_RE.sub(" ", cleaned)

    tokens: List[Tuple[str, float, Optional[float]]] = []
    for m in _NUMERIC_TOKEN_RE.finditer(cleaned):
        raw_full = m.group(0).strip()
        num_str = m.group(1).replace(",", "")
        suffix = (m.group(2) or "").lower()
        try:
            base_val = float(num_str)
        except ValueError:
            continue

        # Ignore standalone calendar years without currency/%/scale suffix
        has_currency = any(ch in raw_full for ch in "$€£¥₹")
        if (
            not has_currency
            and not suffix
            and base_val.is_integer()
            and 1990 <= int(base_val) <= 2035
        ):
            continue

        scaled: Optional[float] = None
        if suffix in _SCALE_MAP:
            scaled = base_val * _SCALE_MAP[suffix]
        tokens.append((raw_full, base_val, scaled))
    return tokens


def _collect_ground_truth_numbers(
    facts: Sequence[Dict[str, Any]],
    articles: Sequence[Dict[str, Any]],
) -> List[float]:
    """Collects all grounded numeric values from official API facts and retrieved articles."""
    gt: List[float] = []
    for f in facts:
        rv = f.get("raw_value")
        if rv is not None:
            try:
                fv = float(rv)
                gt.append(fv)
                # Also allow natural scaled display (e.g., USD in billions/trillions)
                if abs(fv) >= 1e12:
                    gt.append(fv / 1e12)
                if abs(fv) >= 1e9:
                    gt.append(fv / 1e9)
                if abs(fv) >= 1e6:
                    gt.append(fv / 1e6)
            except (TypeError, ValueError):
                pass
        for _raw, bv, sv in extract_numeric_tokens(str(f.get("metric_value") or "")):
            gt.append(bv)
            if sv is not None:
                gt.append(sv)

    for art in articles:
        blob = f"{art.get('title', '')} {art.get('summary', '')} {art.get('body_excerpt', '')}"
        for _raw, bv, sv in extract_numeric_tokens(blob):
            gt.append(bv)
            if sv is not None:
                gt.append(sv)
    return gt


def number_matches_ground_truth(
    base_val: float,
    scaled_val: Optional[float],
    ground_truth: Sequence[float],
    *,
    rel_tol: float = 0.02,
    abs_tol: float = 0.06,
) -> bool:
    """Checks whether a numeric claim matches any grounded value within rounding tolerance."""
    candidates = [base_val] + ([scaled_val] if scaled_val is not None else [])
    for cand in candidates:
        for gt in ground_truth:
            diff = abs(cand - gt)
            if diff <= abs_tol or (abs(gt) > 0 and diff / abs(gt) <= rel_tol):
                return True
    return False


def check_text_numbers(
    text: str,
    ground_truth: Sequence[float],
) -> Tuple[bool, List[str]]:
    """Returns (all_grounded, list_of_ungrounded_raw_tokens)."""
    ungrounded: List[str] = []
    for raw_tok, bv, sv in extract_numeric_tokens(text):
        if not number_matches_ground_truth(bv, sv, ground_truth):
            ungrounded.append(raw_tok)
    return len(ungrounded) == 0, ungrounded


def _log_audit(
    conn,
    dossier_id: Optional[int],
    check_type: str,
    passed: bool,
    raw_excerpt: str,
    reason: str,
    now_iso: str,
) -> None:
    if conn is None or dossier_id is None:
        return
    conn.execute(
        """
        INSERT INTO verification_audit (dossier_id, check_type, passed, raw_excerpt, reason, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (dossier_id, check_type, 1 if passed else 0, raw_excerpt[:400], reason[:240], now_iso),
    )


def verify_dossier_payload(
    payload: Dict[str, Any],
    facts: Sequence[Dict[str, Any]],
    articles: Sequence[Dict[str, Any]],
    *,
    dossier_id: Optional[int] = None,
    db_path: str = "",
) -> Tuple[Dict[str, Any], str, Dict[str, int]]:
    """
    Deterministic Number & Quote Lock gate for synthesized dossier payloads.

    Returns:
        (verified_payload, verification_status, stats)
        verification_status is 'verified' if zero items were stripped, else 'stripped_partial'.
    """
    gt_numbers = _collect_ground_truth_numbers(facts, articles)
    now_iso = utc_now_iso()
    conn = None
    if dossier_id is not None and db_path:
        init_db(db_path)
        conn = get_db_connection(db_path)

    stats = {
        "quotes_kept": 0,
        "quotes_stripped": 0,
        "items_kept": 0,
        "items_stripped": 0,
    }

    try:
        # 1. Verbatim Quote Lock
        verified_quotes: List[Dict[str, Any]] = []
        for q_obj in payload.get("quotes") or []:
            if isinstance(q_obj, str):
                q_text = q_obj
                q_meta = {"quote": q_text, "speaker": "", "source": "", "url": ""}
            elif isinstance(q_obj, dict):
                q_text = str(q_obj.get("quote") or "")
                q_meta = dict(q_obj)
            else:
                continue
            ok, matched_url, reason = verify_verbatim_quote(q_text, articles)
            _log_audit(conn, dossier_id, "quote_lock", ok, q_text, reason, now_iso)
            if ok:
                if not q_meta.get("url") and matched_url:
                    q_meta["url"] = matched_url
                verified_quotes.append(q_meta)
                stats["quotes_kept"] += 1
            else:
                stats["quotes_stripped"] += 1

        # Helper to filter string lists through Number Lock
        def _filter_str_list(items: Sequence[Any], field_label: str) -> List[str]:
            kept: List[str] = []
            for item in items or []:
                s = str(item or "").strip()
                if not s:
                    continue
                ok, bad_nums = check_text_numbers(s, gt_numbers)
                if ok:
                    kept.append(s)
                    stats["items_kept"] += 1
                else:
                    _log_audit(
                        conn,
                        dossier_id,
                        "number_lock",
                        False,
                        s,
                        f"{field_label}: ungrounded number(s) {', '.join(bad_nums)}",
                        now_iso,
                    )
                    stats["items_stripped"] += 1
            return kept

        # 2. Numeric Lock across brief bullets, confirmed, unverified
        verified_bullets = _filter_str_list(payload.get("brief_bullets") or [], "brief_bullets")
        verified_confirmed = _filter_str_list(payload.get("confirmed") or [], "confirmed")
        verified_unverified = _filter_str_list(payload.get("unverified") or [], "unverified")

        # 3. Numeric Lock across 3-Horizon Future Impact Matrix
        raw_matrix = payload.get("impact_matrix") or {}
        verified_matrix: Dict[str, Any] = {
            "immediate": _filter_str_list(raw_matrix.get("immediate") or [], "impact.immediate"),
            "medium_term": _filter_str_list(raw_matrix.get("medium_term") or [], "impact.medium_term"),
            "structural": _filter_str_list(raw_matrix.get("structural") or [], "impact.structural"),
            "watch_triggers": [],
        }
        for trig in raw_matrix.get("watch_triggers") or []:
            if isinstance(trig, dict):
                label = str(trig.get("event") or trig.get("label") or "")
                ok, bad_nums = check_text_numbers(label, gt_numbers)
                if ok:
                    verified_matrix["watch_triggers"].append(trig)
                    stats["items_kept"] += 1
                else:
                    _log_audit(
                        conn,
                        dossier_id,
                        "number_lock",
                        False,
                        label,
                        f"watch_triggers: ungrounded number(s) {', '.join(bad_nums)}",
                        now_iso,
                    )
                    stats["items_stripped"] += 1

        if conn is not None:
            conn.commit()
    finally:
        if conn is not None:
            conn.close()

    cleaned_payload = {
        "brief_bullets": verified_bullets,
        "confirmed": verified_confirmed,
        "unverified": verified_unverified,
        "quotes": verified_quotes,
        "impact_matrix": verified_matrix,
    }
    status = (
        "verified"
        if (stats["quotes_stripped"] == 0 and stats["items_stripped"] == 0)
        else "stripped_partial"
    )
    return cleaned_payload, status, stats
