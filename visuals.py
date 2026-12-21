"""
Meridian — Story-Adaptive Visual Representation Engine.

Selects the exact best chart/dataset archetype for each specific geopolitical story
(headline + summary + countries) rather than generic pillar-only charts, AND extracts
verbatim-verified Event-Specific Number Callouts directly from the story's sources.
"""

import re
from typing import Any, Dict, List, Sequence, Set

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
        for field in (str(art.get("title") or ""), str(art.get("summary") or "")):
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
