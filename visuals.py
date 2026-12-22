"""
Meridian — Story-Adaptive Visual Representation Engine.

Selects the exact best chart/dataset archetype for each specific geopolitical story
(headline + summary + countries) rather than generic pillar-only charts, AND extracts
verbatim-verified Event-Specific Number Callouts directly from the story's sources.
"""

import re
from typing import Any, Dict, List, Optional, Sequence, Set

_TOPIC_PATTERNS: Dict[str, re.Pattern] = {
    "oil": re.compile(
        r"\b(crude|brent|wti|oil\s+price|oil\s+output|oil\s+export|oil\s+import|"
        r"opec\+?|tanker|refinery|petroleum|hormuz|barrel|barrels|shadow\s+fleet)\b",
        re.IGNORECASE,
    ),
    "lng": re.compile(
        r"\b(lng|natural\s+gas|gas\s+pipeline|gas\s+storage|ttf|gazprom|qatarenergy|gas\s+supply)\b",
        re.IGNORECASE,
    ),
    "gold": re.compile(r"\b(gold\s+price|gold\s+reserve|bullion|precious\s+metal|gold\s+imports?)\b", re.IGNORECASE),
    "copper": re.compile(r"\b(copper|critical\s+mineral|rare\s+earth|lithium|cobalt|mining\s+export)\b", re.IGNORECASE),
    "wheat": re.compile(r"\b(wheat|grain\s+export|grain\s+corridor|food\s+price|fertilizer|rice\s+export)\b", re.IGNORECASE),
    "rates_inflation": re.compile(
        r"\b(interest\s+rate|policy\s+rate|rate\s+hike|rate\s+cut|inflation|cpi|"
        r"central\s+bank|federal\s+reserve|fed\s+rate|ecb|rbi|pboc|boj|bank\s+of\s+england|"
        r"currency|exchange\s+rate|forex|rupee|yuan|renminbi|yen|euro\s+falls|dollar\s+surges)\b",
        re.IGNORECASE,
    ),
    "sanctions_debt": re.compile(
        r"\b(sanction|sanctions|ofac|sdn|asset\s+freeze|restrictive\s+measure|embargo|"
        r"sovereign\s+debt|debt\s+crisis|default|bailout|imf\s+loan|bond\s+yield|fiscal\s+deficit)\b",
        re.IGNORECASE,
    ),
    "bilateral_trade": re.compile(
        r"\b(tariff|tariffs|customs\s+dut(?:y|ies)|additional\s+duties|trade\s+war|"
        r"trade\s+deal|trade\s+pact|fta|export\s+control|export\s+ban|import\s+ban|"
        r"semiconductor|chip\s+ban|wto|supply\s+chain|dumping|bilateral\s+trade)\b",
        re.IGNORECASE,
    ),
    "defense_military": re.compile(
        r"\b(defense|defence|military|army|navy|naval|missile|airstrike|nato|aukus|quad|"
        r"arms\s+deal|arms\s+transfer|weapon|border\s+clash|conflict|war|troops|submarine|"
        r"fighter\s+jet|airspace|ceasefire|security\s+pact|deterrence|nuclear\s+weapon)\b",
        re.IGNORECASE,
    ),
}

# Verbatim event-specific figure patterns (currency, percentages, durations, counts of ships/packages/troops)
_STORY_NUM_RE = re.compile(
    r"(?P<val>"
    r"(?:US|EU|UK)?[$€£¥₹]\s*\d+(?:,\d{3})*(?:\.\d+)?(?:\s*(?:trillion|billion|million|bn|mn|tn|t|b|m)\b)?|"
    r"\d+(?:\.\d+)?\s*(?:%|percent)\b|"
    r"\d+(?:,\d{3})*\s+(?:billion|million|trillion)\s+(?:dollars|euros|barrels|tonnes|tons)\b|"
    r"\d+(?:,\d{3})*\s+(?:vessels|tankers|ships|sanctions|entities|troops|soldiers|missiles|countries|years|months|days)\b|"
    r"\d+(?:st|nd|rd|th)\s+(?:package|sanctions\s+package|round)\b"
    r")",
    re.IGNORECASE,
)


def detect_story_topics(title: str, summary: str = "", pillar: str = "trade") -> List[str]:
    """
    Returns ordered list of specific quantitative topics matched in this story,
    so Chart #1 always reflects the exact headline subject (e.g. LNG vs Oil vs Gold vs Rates).
    """
    # Headline weighted higher than summary
    title_txt = str(title or "")
    full_txt = f"{title_txt}. {summary or ''}"

    scores: Dict[str, int] = {}
    for topic, rx in _TOPIC_PATTERNS.items():
        t_hits = len(rx.findall(title_txt))
        s_hits = len(rx.findall(str(summary or "")))
        sc = t_hits * 3 + s_hits
        if sc > 0:
            scores[topic] = sc

    ordered = [t for t, _sc in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))]
    if ordered:
        return ordered

    # Only fall back to pillar when no specific topic cues matched
    fallback_map = {
        "trade": ["bilateral_trade"],
        "energy": ["oil"],
        "sanctions": ["sanctions_debt"],
        "defense": ["defense_military"],
    }
    # If headline looks purely diplomatic with zero quantitative cues, mark pure_diplomacy
    diplomatic_re = re.compile(r"\b(summit|visit|meets|meeting|condemns|calls\s+for|human\s+rights|election|protest)\b", re.IGNORECASE)
    if diplomatic_re.search(full_txt):
        return ["pure_diplomacy"]
    return fallback_map.get(pillar, ["pure_diplomacy"])


def extract_story_number_callouts(
    articles: Sequence[Dict[str, Any]],
    *,
    max_items: int = 4,
) -> List[Dict[str, str]]:
    """
    Deterministically extracts verbatim event-specific numeric figures from the dossier's
    retrieved articles so readers immediately see concrete numbers from the story itself.
    Every figure is verbatim-grounded to its exact source article.
    """
    callouts: List[Dict[str, str]] = []
    seen_vals: Set[str] = set()

    ordered = sorted(articles, key=lambda a: (int(a.get("source_tier", 2)), str(a.get("published_at", ""))))
    for art in ordered:
        src_name = str(art.get("source_name") or "Source")
        src_url = str(art.get("url") or "")
        for field in (
            str(art.get("title") or ""),
            str(art.get("summary") or ""),
            str(art.get("body_excerpt") or "")[:1400],
        ):
            if not field:
                continue
            for m in _STORY_NUM_RE.finditer(field):
                val = " ".join(m.group("val").split()).strip()
                norm_k = val.lower()
                if not val or norm_k in seen_vals:
                    continue
                # Extract clean surrounding clause (up to ~72 chars) for crisp context label
                start = max(0, m.start() - 32)
                end = min(len(field), m.end() + 42)
                snippet = " ".join(field[start:end].split()).strip(" ,;:-")
                if start > 0:
                    snippet = re.sub(r"^\S+\s+", "", snippet)
                if end < len(field):
                    snippet = re.sub(r"\s+\S+$", "", snippet)
                seen_vals.add(norm_k)
                callouts.append({
                    "value": val,
                    "context": snippet[:90] or str(art.get("title") or "")[:90],
                    "source": src_name,
                    "url": src_url,
                })
                if len(callouts) >= max_items:
                    return callouts
    return callouts


_CHOKEPOINT_PATTERNS: Dict[str, re.Pattern] = {
    "hormuz": re.compile(r"\b(strait\s+of\s+hormuz|hormuz|persian\s+gulf|gulf\s+shipping|gulf\s+tanker|oman\s+strait)\b", re.IGNORECASE),
    "bab_el_mandeb": re.compile(r"\b(red\s+sea|bab\s+el[\-\s]mandeb|houthi|gulf\s+of\s+aden|arabian\s+sea\s+shipping)\b", re.IGNORECASE),
    "suez": re.compile(r"\b(suez\s+canal|suez)\b", re.IGNORECASE),
    "malacca": re.compile(r"\b(strait\s+of\s+malacca|malacca|south\s+china\s+sea\s+shipping)\b", re.IGNORECASE),
    "panama": re.compile(r"\b(panama\s+canal)\b", re.IGNORECASE),
    "bosporus": re.compile(r"\b(bosporus|bosphorus|black\s+sea\s+grain|black\s+sea\s+shipping)\b", re.IGNORECASE),
    "taiwan": re.compile(r"\b(taiwan\s+strait)\b", re.IGNORECASE),
}


def detect_chokepoints(title: str, summary: str = "") -> List[str]:
    """Detects strategic maritime chokepoints referenced in a story for IMF PortWatch data."""
    blob = f"{title or ''} {summary or ''}"
    found: List[str] = []
    for key, rx in _CHOKEPOINT_PATTERNS.items():
        if rx.search(blob):
            found.append(key)
    return found[:2]


def build_shock_simulator(
    dossier: Dict[str, Any],
    facts: Sequence[Dict[str, Any]],
    topics: Sequence[str],
) -> Optional[Dict[str, Any]]:
    """
    Builds a deterministic, zero-hallucination interactive 'What-If Shock Calculator'
    configuration strictly anchored to verified official API figures already fetched
    for this dossier. Returns None when no relevant quantitative anchor exists.
    """
    topic_set = set(topics or [])
    fact_list = list(facts or [])

    # 1. Oil Price Shock Simulator (anchored to live World Bank Brent Crude price)
    if "oil" in topic_set or "hormuz" in str(dossier.get("title", "")).lower():
        brent = None
        for f in fact_list:
            nm = str(f.get("metric_name") or "").lower()
            if "brent" in nm and f.get("raw_value"):
                brent = f
                break
        if brent and float(brent["raw_value"]) > 10:
            base_price = round(float(brent["raw_value"]), 2)
            return {
                "kind": "oil_shock",
                "title": "What-If Crude Oil Shock Calculator",
                "subtitle": f"Anchored to verified Brent crude spot price (${base_price}/bbl, {brent.get('period', '')}, {brent.get('dataset_name', '')}).",
                "slider_label": "Brent Crude Price Move (USD / barrel)",
                "min": -20,
                "max": 50,
                "step": 5,
                "default": 15,
                "unit": "$/bbl",
                "base_value": base_price,
                "base_label": f"Verified Brent ({brent.get('period', '')})",
                "methodology": "Linear sensitivity estimate using benchmark annual net crude import volumes (India ~1.7B bbl/yr, EU ~3.6B bbl/yr, Japan ~0.9B bbl/yr).",
            }

    # 2. Bilateral Tariff Exposure Simulator (anchored to WITS / UN Comtrade bilateral trade volume)
    if "bilateral_trade" in topic_set:
        trade_fact = None
        for f in fact_list:
            nm = str(f.get("metric_name") or "").lower()
            ds = str(f.get("dataset_name") or "").lower()
            if (
                "comtrade" in ds
                or "wits" in ds
                or "bilateral" in nm
                or "exports to" in nm
                or "goods trade" in nm
            ) and f.get("raw_value"):
                trade_fact = f
                break
        if trade_fact and float(trade_fact["raw_value"]) > 0.1:
            raw_val = float(trade_fact["raw_value"])
            base_bn = round(raw_val / 1e9, 2) if raw_val > 1e6 else round(raw_val, 2)
            return {
                "kind": "tariff_shock",
                "title": "What-If Tariff Exposure Calculator",
                "subtitle": f"Anchored to verified {trade_fact['metric_name']} (${base_bn}B, {trade_fact.get('period', '')}, {trade_fact.get('dataset_name', '')}).",
                "slider_label": "Effective Tariff Rate (%)",
                "min": 5,
                "max": 60,
                "step": 5,
                "default": 25,
                "unit": "%",
                "base_value": base_bn,
                "base_label": str(trade_fact["metric_name"]),
                "methodology": "Direct static duty impact = verified annual bilateral trade flow × effective tariff rate (before demand substitution).",
            }

    # 3. Central Bank Policy Rate Simulator (anchored to BIS policy rate)
    if "rates_inflation" in topic_set or "sanctions_debt" in topic_set:
        rate_fact = None
        for f in fact_list:
            nm = str(f.get("metric_name") or "").lower()
            if "policy rate" in nm and f.get("raw_value") is not None:
                rate_fact = f
                break
        if rate_fact:
            base_rate = round(float(rate_fact["raw_value"]), 2)
            return {
                "kind": "rate_shock",
                "title": "What-If Policy Rate Move Simulator",
                "subtitle": f"Anchored to verified {rate_fact['metric_name']} ({base_rate}%, {rate_fact.get('period', '')}, {rate_fact.get('dataset_name', '')}).",
                "slider_label": "Policy Rate Shift (basis points)",
                "min": -150,
                "max": 200,
                "step": 25,
                "default": 50,
                "unit": "bps",
                "base_value": base_rate,
                "base_label": str(rate_fact["metric_name"]),
                "methodology": "Direct policy-rate arithmetic: new rate = verified BIS baseline + bps shift/100; illustrates sovereign refinancing spread pressure.",
            }

    return None
