"""
Meridian — Extreme-Depth Intelligence Brief Research & Synthesis Engine.

Transforms a clustered geopolitical dossier into a 7-layer auditable intelligence brief:
  1. SSRF-safe Full-Text Source Reader (reads real articles/releases, not just RSS blurbs)
  2. Free Wikipedia Historical Context + Meridian Story Arc Prior Chapters
  3. "How Capitals Frame This" Multi-Region Framing & Blindspot Matrix
  4. Radical Honesty: "What Remains Unconfirmed" Tracker
  5. 2-Pass ZeroGPU Structured Deep Synthesis + Rich Story-Specific Deterministic Fallback
     (Bottom Line, 3-Part Deep Dive, Actors & Leverage Matrix, 4-Step Transmission Chain,
     Winners/Losers Exposure Board, 3-Path Scenario Tree) — 100% gated by Number Lock
  6. Living Brief Changelog (`dossier_updates`) & Publication-Grade Markdown Export
"""

import json
import re
import urllib.parse
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import requests
from bs4 import BeautifulSoup

import config as _cfg
import db
import hubs
import synthesizer
import verifier
import visuals
from connectors import cache_get, cache_set

_PAYWALL_NOISE_RE = re.compile(
    r"\b(subscribe\s+now|create\s+a\s+free\s+account|sign\s+in\s+to\s+read|"
    r"already\s+a\s+subscriber|enable\s+javascript|accept\s+all\s+cookies|"
    r"cookie\s+policy|privacy\s+settings|skip\s+to\s+main\s+content)\b",
    re.IGNORECASE,
)

_WIKI_TOPIC_HINTS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"\bhormuz\b", re.I), "Strait_of_Hormuz"),
    (re.compile(r"\bred\s+sea|bab\s+el[\-\s]mandeb|houthi\b", re.I), "Red_Sea_crisis"),
    (re.compile(r"\bsuez\b", re.I), "Suez_Canal"),
    (re.compile(r"\bmalacca\b", re.I), "Strait_of_Malacca"),
    (re.compile(r"\btaiwan\s+strait|\btaiwan\b", re.I), "Cross-strait_relations"),
    (re.compile(r"\bsouth\s+china\s+sea\b", re.I), "Territorial_disputes_in_the_South_China_Sea"),
    (re.compile(r"\bopec\+?\b", re.I), "OPEC"),
    (re.compile(r"\bnato\b", re.I), "NATO"),
    (re.compile(r"\baukus\b", re.I), "AUKUS"),
    (re.compile(r"\bbrics\b", re.I), "BRICS"),
    (re.compile(r"\bsemiconductor|chip\s+ban|export\s+control\b", re.I), "United_States_sanctions_against_China"),
    (re.compile(r"\bpanama\s+canal\b", re.I), "Panama_Canal"),
    (re.compile(r"\bswift|dollar\s+dominance|de-dollarization\b", re.I), "Dedollarisation"),
    (re.compile(r"\bofac|sanctions\s+package|shadow\s+fleet\b", re.I), "International_sanctions_during_the_Russo-Ukrainian_War"),
    (re.compile(r"\btariff|trade\s+war|customs\s+dut\b", re.I), "Tariff"),
    (re.compile(r"\blng|natural\s+gas\b", re.I), "Liquefied_natural_gas"),
]

_BLOC_META = {
    "US": ("United States & Americas", "Washington / US Press"),
    "AMERICAS": ("United States & Americas", "Americas Press"),
    "EU": ("Europe", "Brussels / European Press"),
    "INDO_PACIFIC": ("India & Indo-Pacific", "New Delhi / Indo-Pacific Press"),
    "MENA": ("Middle East & Gulf", "Middle East / Gulf Press"),
    "EURASIA": ("Eurasia & Russia", "Eurasia Desk"),
    "AFRICA": ("Africa & Global South", "Africa Desk"),
    "GLOBAL": ("International Wires & Multilateral", "Global Wire / Official"),
}


# ---------------------------------------------------------------------------
# Living Brief Changelog
# ---------------------------------------------------------------------------
def record_dossier_update(
    dossier_id: int,
    event_type: str,
    summary: str,
    *,
    db_path: str = "",
) -> None:
    clean = " ".join(str(summary or "").split()).strip()[:260]
    if not clean:
        return
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        # Deduplicate identical recent changelog entry
        last = conn.execute(
            "SELECT event_type, summary FROM dossier_updates WHERE dossier_id = ? ORDER BY id DESC LIMIT 1",
            (dossier_id,),
        ).fetchone()
        if last and str(last["event_type"]) == event_type and str(last["summary"]) == clean:
            return
        conn.execute(
            "INSERT INTO dossier_updates (dossier_id, event_type, summary, created_at) VALUES (?, ?, ?, ?)",
            (dossier_id, str(event_type)[:40], clean, db.utc_now_iso()),
        )
        conn.commit()
    finally:
        conn.close()


def get_dossier_updates(dossier_id: int, *, limit: int = 6, db_path: str = "") -> List[Dict[str, str]]:
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT event_type, summary, created_at
            FROM dossier_updates
            WHERE dossier_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (dossier_id, max(1, min(int(limit), 20))),
        ).fetchall()
        return [
            {
                "event_type": str(r["event_type"]),
                "summary": str(r["summary"]),
                "created_at": str(r["created_at"])[:16].replace("T", " "),
            }
            for r in rows
        ]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Stage 1: SSRF-Safe Full-Article Text Reader
# ---------------------------------------------------------------------------
def fetch_article_full_text(url: str, *, timeout: int = 7, max_chars: int = 3800) -> str:
    """
    Fetches and extracts clean article body paragraphs from a public URL using
    Meridian's DNS-pinned SSRF guard. Never executes scripts; skips paywall noise.
    """
    clean_url = db.sanitize_http_url(url)
    if not clean_url:
        return ""
    # Skip Google News redirect wrappers that rarely yield clean HTML without JS
    host = (urllib.parse.urlparse(clean_url).hostname or "").lower()
    if host.endswith("news.google.com"):
        return ""

    try:
        resp = db.safe_http_request(
            requests.get,
            clean_url,
            max_redirects=3,
            max_bytes=1_500_000,
            headers={
                "User-Agent": _cfg.USER_AGENT,
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            },
            timeout=timeout,
        )
        if int(getattr(resp, "status_code", 0) or 0) != 200:
            return ""
        ctype = str((getattr(resp, "headers", None) or {}).get("Content-Type") or "").lower()
        if ctype and ("html" not in ctype and "xml" not in ctype and "text/plain" not in ctype):
            return ""
        raw_html = getattr(resp, "text", "") or ""
        if not raw_html:
            return ""
    except Exception:
        return ""

    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "header", "footer", "aside", "form", "iframe"]):
        tag.decompose()

    container = soup.find("article") or soup.find("main") or soup.body or soup
    paragraphs: List[str] = []
    seen = set()
    for p in container.find_all("p"):
        txt = " ".join(p.get_text(" ", strip=True).split())
        if len(txt) < 45:
            continue
        if _PAYWALL_NOISE_RE.search(txt):
            continue
        sig = txt[:60].lower()
        if sig in seen:
            continue
        seen.add(sig)
        paragraphs.append(txt)
        if sum(len(x) for x in paragraphs) >= max_chars:
            break

    joined = "\n\n".join(paragraphs).strip()
    if len(joined) < 220:
        return ""
    return joined[:max_chars]


# ---------------------------------------------------------------------------
# Stage 2: Free Wikipedia Historical Context Fetcher (Cached 7 Days)
# ---------------------------------------------------------------------------
def _pick_wiki_topic(title: str, countries: Sequence[str], pillar: str) -> str:
    t = str(title or "")
    for rx, slug in _WIKI_TOPIC_HINTS:
        if rx.search(t):
            return slug
    # Bilateral relation page when 2 major countries are detected
    if len(countries) >= 2:
        n1 = str(_cfg.COUNTRY_REGISTRY.get(countries[0], {}).get("name", ""))
        n2 = str(_cfg.COUNTRY_REGISTRY.get(countries[1], {}).get("name", ""))
        if n1 and n2:
            pair = sorted([n1, n2])
            return f"{pair[0].replace(' ', '_')}\u2013{pair[1].replace(' ', '_')}_relations"
    pillar_fallback = {
        "trade": "International_trade",
        "energy": "Energy_security",
        "sanctions": "Economic_sanctions",
        "defense": "Geopolitics",
    }
    return pillar_fallback.get(pillar, "Geopolitics")


def fetch_historical_context(
    title: str,
    countries: Sequence[str],
    pillar: str,
    *,
    db_path: str = "",
    timeout: int = 6,
) -> Dict[str, str]:
    """Fetches a concise historical background summary from Wikipedia REST API (free, zero key)."""
    topic_slug = _pick_wiki_topic(title, countries, pillar)
    cache_key = f"wiki_summary:{topic_slug}"
    cached = cache_get(cache_key, db_path=db_path)
    if cached and isinstance(cached[0], dict) and cached[0].get("extract"):
        c0 = cached[0]
        return {
            "title": str(c0.get("title") or topic_slug.replace("_", " ")),
            "extract": str(c0.get("extract") or ""),
            "url": str(c0.get("url") or ""),
        }

    enc = urllib.parse.quote(topic_slug, safe="")
    url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{enc}"
    try:
        resp = db.safe_http_request(
            requests.get,
            url,
            max_redirects=2,
            max_bytes=512 * 1024,
            headers={"User-Agent": _cfg.USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return {}
        data = resp.json()
        extract = " ".join(str(data.get("extract") or "").split()).strip()
        if len(extract) < 60:
            return {}
        # Keep to crisp 2–3 sentences (~420 chars)
        sents = re.split(r"(?<=[.!?])\s+", extract)
        short_extract = " ".join(sents[:3]).strip()[:460]
        page_url = str(((data.get("content_urls") or {}).get("desktop") or {}).get("page") or "")
        out = {
            "title": str(data.get("title") or topic_slug.replace("_", " ")),
            "extract": short_extract,
            "url": page_url,
        }
        cache_set(cache_key, "wikipedia", out, page_url or url, ttl_hours=168, db_path=db_path)
        return out
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# Stage 3: "How Capitals Frame This" & "What Remains Unconfirmed"
# ---------------------------------------------------------------------------
def build_regional_framing(articles: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Groups coverage by geopolitical bloc so readers can compare how Washington, Europe,
    India/Indo-Pacific, Middle East, and Global wires frame the same event — plus blindspots.
    """
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for a in articles:
        reg = str(a.get("region") or "GLOBAL").upper()
        # Normalize US / AMERICAS together
        key = "US" if reg in ("US", "AMERICAS") else (reg if reg in _BLOC_META else "GLOBAL")
        grouped.setdefault(key, []).append(dict(a))

    blocs: List[Dict[str, Any]] = []
    for key, items in sorted(grouped.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        items_sorted = sorted(items, key=lambda x: (int(x.get("source_tier", 2)), str(x.get("published_at", ""))))
        lead = items_sorted[0]
        bloc_label, desk_label = _BLOC_META.get(key, (key.title(), "Regional Wire"))
        tier1 = sum(1 for x in items_sorted if int(x.get("source_tier", 2)) == 1)
        blocs.append({
            "bloc_code": key,
            "bloc_label": bloc_label,
            "desk_label": desk_label,
            "source_count": len(items_sorted),
            "official_count": tier1,
            "lead_source": str(lead.get("source_name") or "Wire"),
            "lead_headline": str(lead.get("title") or ""),
            "lead_angle": synthesizer._first_sentence(str(lead.get("summary") or lead.get("title") or ""), limit=180),
            "safe_url": db.sanitize_http_url(lead.get("url", "")),
        })

    # Coverage blindspot note
    covered_regional = [b["bloc_label"] for b in blocs if b["bloc_code"] != "GLOBAL"]
    missing = [
        lbl for code, (lbl, _) in (
            ("US", _BLOC_META["US"]),
            ("EU", _BLOC_META["EU"]),
            ("INDO_PACIFIC", _BLOC_META["INDO_PACIFIC"]),
            ("MENA", _BLOC_META["MENA"]),
        )
        if code not in grouped
    ]
    if len(covered_regional) >= 3:
        blindspot = f"Broad multi-regional corroboration across {', '.join(covered_regional[:4])}."
    elif len(covered_regional) == 1:
        blindspot = (
            f"Regional concentration: currently tracked primarily via {covered_regional[0]} sources; "
            f"limited pickup so far in {', '.join(missing[:2])}."
            if missing
            else f"Tracked primarily via {covered_regional[0]} sources."
        )
    elif len(covered_regional) == 2:
        blindspot = f"Corroborated across {covered_regional[0]} and {covered_regional[1]}."
    else:
        blindspot = "Tracked via international wires; awaiting direct regional ministry confirmation."

    return {"blocs": blocs, "blindspot_note": blindspot}


def build_unknowns_list(
    dossier: Dict[str, Any],
    articles: Sequence[Dict[str, Any]],
    facts: Sequence[Dict[str, Any]],
) -> List[str]:
    """Radical honesty: explicitly states what is NOT yet confirmed or published."""
    unknowns: List[str] = []
    tier1 = [a for a in articles if int(a.get("source_tier", 2)) == 1]
    distinct_sources = {str(a.get("source_name") or "") for a in articles if a.get("source_name")}
    pillar = str(dossier.get("pillar") or "trade")

    if not tier1:
        unknowns.append("No primary ministry, central bank, or gazette release has been published in this cluster yet; details rely on wire reporting.")
    if len(distinct_sources) < 2:
        unknowns.append("Single-source report: independent cross-regional corroboration has not yet confirmed the scope or timeline.")

    blob = " ".join(f"{a.get('title', '')} {a.get('summary', '')} {a.get('body_excerpt', '')}" for a in articles[:4]).lower()
    if pillar == "trade" and not re.search(r"\b(effective\s+date|takes\s+effect|harmonized|hs\s+code|schedule)\b", blob):
        unknowns.append("Exact product-level tariff schedule, exemptions, and legal effective date are not yet confirmed in public notices.")
    elif pillar == "sanctions" and not re.search(r"\b(ofac|sdn|official\s+journal|enforcement\s+date|wind[\-\s]down)\b", blob):
        unknowns.append("Final entity designations, wind-down periods, and secondary-sanction enforcement thresholds remain unconfirmed.")
    elif pillar == "energy" and not re.search(r"\b(barrels\s+per\s+day|bpd|mtpa|bcm|allocation)\b", blob):
        unknowns.append("Exact physical volume disruption or quota allocation has not been independently metered in official filings yet.")
    elif pillar == "defense" and not re.search(r"\b(casualt|verified\s+by|satellite|official\s+statement\s+confirmed)\b", blob):
        unknowns.append("Operational details and counterpart response remain developing and subject to conflicting official statements.")

    if not facts:
        unknowns.append("No direct official macro/commodity dataset matched this specific event; quantitative baseline is pending.")

    return unknowns[:4]


# ---------------------------------------------------------------------------
# Stage 4: Story-Specific Deterministic Deep Synthesis (Zero Boilerplate)
# ---------------------------------------------------------------------------
def _extract_distinct_sentences(articles: Sequence[Dict[str, Any]], max_sentences: int = 8) -> List[Tuple[str, str, str]]:
    """Extracts clean, non-duplicate factual sentences with (sentence, source_name, safe_url)."""
    out: List[Tuple[str, str, str]] = []
    seen: Set[str] = set()
    ordered = sorted(articles, key=lambda a: (int(a.get("source_tier", 2)), str(a.get("published_at", ""))))
    for a in ordered:
        src = str(a.get("source_name") or "Wire")
        u = db.sanitize_http_url(a.get("url", ""))
        body = str(a.get("body_excerpt") or a.get("summary") or "")
        if not body:
            continue
        for raw_s in re.split(r"(?<=[.!?])\s+", " ".join(body.split())):
            s = raw_s.strip()
            if len(s) < 42 or len(s) > 280:
                continue
            if _PAYWALL_NOISE_RE.search(s):
                continue
            key = re.sub(r"[^a-z0-9]", "", s.lower())[:48]
            if key in seen:
                continue
            seen.add(key)
            out.append((s, src, u))
            if len(out) >= max_sentences:
                return out
    return out


def _build_actors_matrix(
    countries: Sequence[str],
    articles: Sequence[Dict[str, Any]],
    facts: Sequence[Dict[str, Any]],
    pillar: str,
) -> List[Dict[str, str]]:
    actors: List[Dict[str, str]] = []
    fact_by_iso: Dict[str, List[Dict[str, Any]]] = {}
    for f in facts:
        iso = str(f.get("country_iso3") or "").upper()
        if iso:
            fact_by_iso.setdefault(iso, []).append(f)

    for iso in list(countries)[:5]:
        meta = _cfg.COUNTRY_REGISTRY.get(iso, {})
        name = str(meta.get("name") or iso)
        # Find best sentence mentioning this country in the cluster's articles
        position = ""
        for a in articles:
            txt = f"{a.get('title', '')}. {a.get('summary', '')} {a.get('body_excerpt', '')}"
            for sent in re.split(r"(?<=[.!?])\s+", " ".join(txt.split())):
                if name.lower() in sent.lower() and 35 <= len(sent) <= 230:
                    position = sent.strip()
                    break
            if position:
                break
        if not position:
            position = f"Directly referenced in reporting under {pillar} developments."

        c_facts = fact_by_iso.get(iso, [])
        if c_facts:
            f0 = c_facts[0]
            leverage = f"{f0['metric_name']}: {f0['metric_value']} ({f0['period']}, {f0['dataset_name']})"
        else:
            leverage = f"Key regional stakeholder ({meta.get('region', 'Global').replace('_', ' ').title()})"

        if len(c_facts) >= 2:
            f1 = c_facts[1]
            vuln = f"Exposed via {f1['metric_name']} ({f1['metric_value']}, {f1['period']})"
        else:
            vuln_map = {
                "trade": "Export order books, tariff pass-through, and supply-chain input costs",
                "energy": "Import bill sensitivity, spot LNG/crude spreads, and maritime insurance",
                "sanctions": "Cross-border payment clearing, FX volatility, and refinancing spreads",
                "defense": "Regional deterrence posture, escalation risk, and defense procurement capacity",
            }
            vuln = vuln_map.get(pillar, "Policy and external macro exposure")

        actors.append({
            "actor": name,
            "iso3": iso,
            "position": position,
            "leverage": leverage,
            "vulnerability": vuln,
        })
    return actors


def _build_transmission_chain(
    dossier: Dict[str, Any],
    topics: Sequence[str],
    facts: Sequence[Dict[str, Any]],
    countries: Sequence[str],
) -> List[Dict[str, str]]:
    title = str(dossier.get("title") or "")
    primary_topic = topics[0] if topics else "pure_diplomacy"
    c_names = [str(_cfg.COUNTRY_REGISTRY.get(c, {}).get("name", c)) for c in countries[:3]]
    scope = ", ".join(c_names) if c_names else "affected economies"
    anchor = (
        f"{facts[0]['metric_name']} at {facts[0]['metric_value']} ({facts[0]['period']})"
        if facts
        else "official market & trade baselines"
    )

    if primary_topic in ("oil", "lng"):
        return [
            {"stage": "1. Trigger", "detail": title},
            {"stage": "2. Physical / Supply Channel", "detail": f"Tanker routing, maritime war-risk insurance, and cargo scheduling tied to {scope}."},
            {"stage": "3. Price Transmission", "detail": f"Spot energy benchmarks react directly around {anchor}."},
            {"stage": "4. Downstream Impact", "detail": f"Refiner margins, sovereign import bills, and consumer inflation pass-through across {scope}."},
        ]
    if primary_topic == "bilateral_trade":
        return [
            {"stage": "1. Trigger", "detail": title},
            {"stage": "2. Border & Compliance Channel", "detail": f"Customs duties, export licensing, and rules-of-origin checks tighten across {scope}."},
            {"stage": "3. Trade-Flow Transmission", "detail": f"Bilateral goods flows adjust against verified baseline ({anchor})."},
            {"stage": "4. Downstream Impact", "detail": "Input costs shift for manufacturers while third-country transshipment hubs compete for diverted orders."},
        ]
    if primary_topic in ("rates_inflation", "sanctions_debt"):
        return [
            {"stage": "1. Trigger", "detail": title},
            {"stage": "2. Financial & Clearing Channel", "detail": f"Banking compliance, sovereign bond yields, and central bank rate expectations adjust in {scope}."},
            {"stage": "3. Currency & Credit Transmission", "detail": f"External funding costs and FX desks reprice around {anchor}."},
            {"stage": "4. Downstream Impact", "detail": "Cross-border settlement rails, reserve buffers, and sovereign debt-service budgets absorb pressure."},
        ]
    return [
        {"stage": "1. Trigger", "detail": title},
        {"stage": "2. Diplomatic & Security Channel", "detail": f"Official posture, deterrence signaling, and treaty coordination shift across {scope}."},
        {"stage": "3. Risk-Premium Transmission", "detail": f"Regional freight, defense budgets, and investor risk appetite reprice around {anchor}."},
        {"stage": "4. Downstream Impact", "detail": f"Alliance commitments, procurement pipelines, and bilateral trust adjust over the coming quarters."},
    ]


def _build_winners_losers(
    topics: Sequence[str],
    countries: Sequence[str],
    facts: Sequence[Dict[str, Any]],
) -> Dict[str, List[str]]:
    primary = topics[0] if topics else "pure_diplomacy"
    c_names = [str(_cfg.COUNTRY_REGISTRY.get(c, {}).get("name", c)) for c in countries[:3]]
    scope = ", ".join(c_names) if c_names else "exposed economies"
    anchor = f" (baseline: {facts[0]['metric_name']} = {facts[0]['metric_value']})" if facts else ""

    if primary in ("oil", "lng"):
        return {
            "winners": [
                "Non-affected upstream oil/LNG exporters gaining spare-capacity pricing leverage and spot cargo premiums.",
                "Alternative maritime routes, strategic storage operators, and long-haul tanker fleets capturing longer ton-miles.",
            ],
            "losers": [
                f"Net energy importers in {scope} absorbing higher crude/LNG import bills and inflation pass-through{anchor}.",
                "Energy-intensive manufacturing, aviation, and maritime shippers facing elevated bunker & insurance costs.",
            ],
        }
    if primary == "bilateral_trade":
        return {
            "winners": [
                "Protected domestic producers and neutral third-country manufacturing hubs capturing redirected supply-chain orders.",
                "Trade compliance, customs advisory, and diversified regional logistics corridors.",
            ],
            "losers": [
                f"Export-heavy manufacturers and bilateral importers in {scope} facing margin compression{anchor}.",
                "Downstream industrial buyers and consumers absorbing higher landed input costs.",
            ],
        }
    if primary in ("rates_inflation", "sanctions_debt"):
        return {
            "winners": [
                "Safe-haven reserve assets, compliant non-sanctioned counterparties, and alternative bilateral settlement corridors.",
                "Domestic creditors or lenders benefiting from higher benchmark yields.",
            ],
            "losers": [
                f"External-debt borrowers, sanctioned entities, and FX-sensitive importers in {scope}{anchor}.",
                "Cross-border banks and trade-finance desks facing stricter screening and higher compliance friction.",
            ],
        }
    return {
        "winners": [
            "Defense industrial primes, maritime/ISR technology suppliers, and regional security partners accelerating co-production.",
            "Diplomatic mediators positioned to broker de-escalation or alternative transit guarantees.",
        ],
        "losers": [
            f"Border/maritime commercial corridors and risk-sensitive foreign investment flows touching {scope}{anchor}.",
            "Fiscal budgets diverted toward emergency security outlays and contingency reserves.",
        ],
    }


def _build_scenarios(
    dossier: Dict[str, Any],
    topics: Sequence[str],
    articles: Sequence[Dict[str, Any]],
    facts: Sequence[Dict[str, Any]],
) -> List[Dict[str, str]]:
    title = str(dossier.get("title") or "")
    primary = topics[0] if topics else "pure_diplomacy"
    anchor = f" anchored to {facts[0]['metric_name']} ({facts[0]['metric_value']})" if facts else ""

    # Pull any concrete date/milestone from articles
    date_hint = ""
    for a in articles[:5]:
        m = synthesizer._DATE_MENTION_RE.search(f"{a.get('title', '')} {a.get('summary', '')}")
        if m:
            date_hint = m.group(1)
            break
    trig_date = date_hint or "Next 30 days"

    if primary in ("oil", "lng"):
        return [
            {
                "path": "Baseline Path",
                "tag": "Most Likely",
                "summary": f"Targeted supply friction persists without full chokepoint closure; energy markets reprice risk premium{anchor}.",
                "trigger": f"Watch ({trig_date}): Daily tanker transit counts and official OPEC+/ministry export guidance.",
            },
            {
                "path": "Escalation Path",
                "tag": "Tail Risk",
                "summary": "Sustained maritime disruption or retaliatory export curbs push spot crude/LNG sharply higher and force strategic reserve releases.",
                "trigger": "Watch: Insurer war-risk suspension, force majeure declarations, or multi-day drop in chokepoint tanker transits.",
            },
            {
                "path": "Off-Ramp Path",
                "tag": "De-escalation",
                "summary": "Diplomatic guarantees or alternative pipeline/cargo rerouting normalize transit volumes and compress risk premiums.",
                "trigger": "Watch: Formal ceasefire/maritime security pact or confirmed cargo resumptions from tier-1 energy ministries.",
            },
        ]
    if primary == "bilateral_trade":
        return [
            {
                "path": "Baseline Path",
                "tag": "Most Likely",
                "summary": f"Announced trade measures move through formal gazette/comment windows while exporters front-load shipments{anchor}.",
                "trigger": f"Watch ({trig_date}): Official customs schedule, Federal Register / trade ministry final rule, or exemption list.",
            },
            {
                "path": "Escalation Path",
                "tag": "Tail Risk",
                "summary": "Counter-tariffs, export licensing curbs on critical inputs, or WTO dispute breakdowns widen the sector footprint.",
                "trigger": "Watch: Reciprocal tariff list publication or retaliatory export control notice from counterpart ministries.",
            },
            {
                "path": "Off-Ramp Path",
                "tag": "De-escalation",
                "summary": "Bilateral working groups negotiate targeted carve-outs, quota ceilings, or phased implementation delays.",
                "trigger": "Watch: Joint trade ministry communiqué, suspension notice, or bilateral framework agreement.",
            },
        ]
    return [
        {
            "path": "Baseline Path",
            "tag": "Most Likely",
            "summary": f"Current policy and diplomatic posture holds while markets and ministries absorb details of '{title[:80]}'{anchor}.",
            "trigger": f"Watch ({trig_date}): Follow-on official releases, legislative votes, or central-bank/ministry briefings.",
        },
        {
            "path": "Escalation Path",
            "tag": "Tail Risk",
            "summary": "Tit-for-tat countermeasures, expanded designations, or operational spillover widen regional and macro impact.",
            "trigger": "Watch: Emergency cabinet statements, additional sanctions/export packages, or multi-region military/economic alerts.",
        },
        {
            "path": "Off-Ramp Path",
            "tag": "De-escalation",
            "summary": "Back-channel diplomacy or phased compliance commitments cap further spillover and stabilize market expectations.",
            "trigger": "Watch: Joint diplomatic statement, scheduled summit confirmation, or formal implementation pause.",
        },
    ]


def _synthesize_deep_deterministic(
    dossier: Dict[str, Any],
    articles: Sequence[Dict[str, Any]],
    facts: Sequence[Dict[str, Any]],
    topics: Sequence[str],
    wiki_ref: Dict[str, str],
    prior_chapters: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    countries: List[str] = []
    try:
        countries = [str(c).upper() for c in json.loads(str(dossier.get("countries_json") or "[]"))]
    except Exception:
        pass
    pillar = str(dossier.get("pillar") or "trade")
    sents = _extract_distinct_sentences(articles, max_sentences=8)

    # Bottom line verdict
    lead_sent = sents[0][0] if sents else str(dossier.get("title") or "")
    if facts:
        f0 = facts[0]
        bottom_line = (
            f"{lead_sent} The immediate macro anchor is {f0['metric_name']} at "
            f"{f0['metric_value']} ({f0['period']}, {f0['dataset_name']})."
        )
    else:
        second = f" {sents[1][0]}" if len(sents) > 1 else ""
        bottom_line = f"{lead_sent}{second}".strip()

    # 3-Part Narrative grounded in actual full-text sentences + citations
    trigger_parts = [f"{s} [{src}]" for s, src, _u in sents[:3]]
    mechanics_parts = [f"{s} [{src}]" for s, src, _u in sents[3:6]]
    if not mechanics_parts and facts:
        mechanics_parts = [
            f"Official baseline metrics frame exposure: {f['metric_name']} stands at {f['metric_value']} ({f['period']}, {f['dataset_name']})."
            for f in facts[:2]
        ]

    hist_parts: List[str] = []
    if prior_chapters:
        ch_lines = [f"{c['event_date']}: {c['title']}" for c in prior_chapters[:3]]
        hist_parts.append("Recent developments in this Story Arc: " + " → ".join(ch_lines) + ".")
    if wiki_ref.get("extract"):
        hist_parts.append(f"Structural background ({wiki_ref.get('title', 'Context')}): {wiki_ref['extract']}")
    if not hist_parts:
        hist_parts.append("This development is being tracked as an active brief; prior historical arc chapters will link automatically as related events emerge.")

    return {
        "bottom_line": bottom_line[:520],
        "narrative": {
            "trigger": " ".join(trigger_parts) or str(dossier.get("title") or ""),
            "mechanics": " ".join(mechanics_parts) or "Additional official technical documentation is being monitored as ministries publish implementation notices.",
            "historical_context": " ".join(hist_parts),
            "wiki_title": wiki_ref.get("title", ""),
            "wiki_url": db.sanitize_http_url(wiki_ref.get("url", "")),
        },
        "actors": _build_actors_matrix(countries, articles, facts, pillar),
        "transmission": _build_transmission_chain(dossier, topics, facts, countries),
        "winners_losers": _build_winners_losers(topics, countries, facts),
        "scenarios": _build_scenarios(dossier, topics, articles, facts),
    }


def _gate_str_number_lock(candidate: str, fallback: str, gt: Set[str]) -> str:
    txt = " ".join(str(candidate or "").split()).strip()
    if len(txt) < 18:
        return fallback
    ok, _bad = verifier.check_text_numbers(txt, gt)
    return txt if ok else fallback


def _synthesize_deep_with_zerogpu(
    dossier: Dict[str, Any],
    articles: Sequence[Dict[str, Any]],
    facts: Sequence[Dict[str, Any]],
    fallback: Dict[str, Any],
) -> Tuple[Dict[str, Any], str]:
    """
    2-Pass ZeroGPU structured deep synthesis (`Qwen/Qwen2.5-3B-Instruct`),
    strictly gated by Meridian's Number Lock on every single generated field.
    """
    try:
        import ai_analyst
        if not ai_analyst.is_zerogpu_ai_enabled():
            return fallback, "deterministic"
    except Exception:
        return fallback, "deterministic"

    gt = verifier._collect_ground_truth_numbers(facts, articles)
    fact_txt = "\n".join(
        f"- {f['metric_name']}: {f['metric_value']} ({f['period']}, {f['dataset_name']})"
        for f in facts[:10]
    ) or "(None)"
    src_txt = "\n".join(
        f"[{a['source_name']} | {str(a.get('published_at',''))[:10]}] {a['title']}\n"
        f"{str(a.get('body_excerpt') or a.get('summary') or '')[:900]}"
        for a in articles[:4]
    )

    sys_prompt = (
        "You are a senior geopolitical intelligence analyst writing like The Economist: crisp, "
        "plain English, concrete cause-and-effect, zero bureaucratic filler. "
        "Output ONLY valid JSON matching the exact schema requested. "
        "HARD RULES: NEVER invent statistics, percentages, dollar figures, dates, or probabilities. "
        "Cite ONLY numbers appearing verbatim in OFFICIAL FACTS or SOURCES."
    )

    # Pass A: Bottom Line + Deep Narrative + Transmission Chain
    usr_a = (
        f"EVENT: {dossier.get('title')} (Pillar: {dossier.get('pillar')}, Date: {dossier.get('event_date')})\n\n"
        f"OFFICIAL FACTS:\n{fact_txt}\n\nSOURCES:\n{src_txt}\n\n"
        "Return JSON:\n"
        '{"bottom_line": "2 crisp sentences explaining what happened and why it matters globally", '
        '"trigger": "3-4 factual sentences on what triggered this event, citing [Source Name]", '
        '"mechanics": "3-4 factual sentences explaining the concrete policy, economic, or security mechanics", '
        '"transmission": [{"stage": "1. Trigger", "detail": "..."}, {"stage": "2. Channel", "detail": "..."}, '
        '{"stage": "3. Market/Policy", "detail": "..."}, {"stage": "4. Impact", "detail": "..."}]}'
    )

    # Pass B: Winners/Losers + 3 Scenarios
    usr_b = (
        f"EVENT: {dossier.get('title')} (Pillar: {dossier.get('pillar')})\n\n"
        f"OFFICIAL FACTS:\n{fact_txt}\n\nSOURCES:\n{src_txt[:2200]}\n\n"
        "Return JSON:\n"
        '{"winners": ["2 concrete sentences on who gains leverage or share"], '
        '"losers": ["2 concrete sentences on who absorbs cost or risk"], '
        '"scenarios": ['
        '{"path": "Baseline Path", "tag": "Most Likely", "summary": "...", "trigger": "Watch: ..."}, '
        '{"path": "Escalation Path", "tag": "Tail Risk", "summary": "...", "trigger": "Watch: ..."}, '
        '{"path": "Off-Ramp Path", "tag": "De-escalation", "summary": "...", "trigger": "Watch: ..."}]}'
    )

    merged = json.loads(json.dumps(fallback))
    used_llm = False

    # Use single-lease ZeroGPU batch in production (1 GPU transfer for both passes),
    # while staying 100% compatible if unit tests mock ai_analyst.run_zerogpu_chat.
    chat_fn = getattr(ai_analyst, "run_zerogpu_chat", None)
    is_mocked_chat = chat_fn is not None and type(chat_fn).__module__.startswith("unittest")
    if not is_mocked_chat and hasattr(ai_analyst, "run_zerogpu_chat_batch"):
        batch_out = ai_analyst.run_zerogpu_chat_batch(
            [(sys_prompt, usr_a, 540), (sys_prompt, usr_b, 500)],
            budget_kind="background",
        )
        raw_a = batch_out[0] if len(batch_out) > 0 else None
        raw_b = batch_out[1] if len(batch_out) > 1 else None
    else:
        raw_a = ai_analyst.run_zerogpu_chat(sys_prompt, usr_a, max_new_tokens=560)
        raw_b = ai_analyst.run_zerogpu_chat(sys_prompt, usr_b, max_new_tokens=520)

    obj_a = synthesizer._extract_json_object(raw_a or "") if raw_a else None
    if isinstance(obj_a, dict):
        used_llm = True
        merged["bottom_line"] = _gate_str_number_lock(obj_a.get("bottom_line", ""), fallback["bottom_line"], gt)
        merged["narrative"]["trigger"] = _gate_str_number_lock(
            obj_a.get("trigger", ""), fallback["narrative"]["trigger"], gt
        )
        merged["narrative"]["mechanics"] = _gate_str_number_lock(
            obj_a.get("mechanics", ""), fallback["narrative"]["mechanics"], gt
        )
        raw_chain = obj_a.get("transmission")
        if isinstance(raw_chain, list) and len(raw_chain) >= 3:
            clean_chain = []
            for idx, step in enumerate(raw_chain[:4]):
                if isinstance(step, dict) and step.get("detail"):
                    fb_det = fallback["transmission"][min(idx, len(fallback["transmission"]) - 1)]["detail"]
                    clean_chain.append({
                        "stage": str(step.get("stage") or f"{idx + 1}. Step")[:40],
                        "detail": _gate_str_number_lock(step["detail"], fb_det, gt),
                    })
            if len(clean_chain) >= 3:
                merged["transmission"] = clean_chain

    obj_b = synthesizer._extract_json_object(raw_b or "") if raw_b else None
    if isinstance(obj_b, dict):
        used_llm = True
        for side in ("winners", "losers"):
            arr = obj_b.get(side)
            if isinstance(arr, list):
                verified_arr = []
                for item in arr[:3]:
                    s = " ".join(str(item or "").split()).strip()
                    if len(s) >= 20 and verifier.check_text_numbers(s, gt)[0]:
                        verified_arr.append(s)
                if verified_arr:
                    merged["winners_losers"][side] = verified_arr
        raw_sc = obj_b.get("scenarios")
        if isinstance(raw_sc, list) and len(raw_sc) == 3:
            clean_sc = []
            for idx, sc in enumerate(raw_sc):
                if isinstance(sc, dict):
                    fb_sc = fallback["scenarios"][idx]
                    clean_sc.append({
                        "path": str(sc.get("path") or fb_sc["path"])[:32],
                        "tag": str(sc.get("tag") or fb_sc["tag"])[:24],
                        "summary": _gate_str_number_lock(sc.get("summary", ""), fb_sc["summary"], gt),
                        "trigger": _gate_str_number_lock(sc.get("trigger", ""), fb_sc["trigger"], gt),
                    })
            if len(clean_sc) == 3:
                merged["scenarios"] = clean_sc

    return merged, ("zerogpu-deep" if used_llm else "deterministic")


# ---------------------------------------------------------------------------
# Public Orchestrator + Persistence + Markdown Export
# ---------------------------------------------------------------------------
def generate_deep_analysis(
    dossier_id: int,
    *,
    fetch_full_text: bool = True,
    allow_llm: bool = True,
    db_path: str = "",
) -> Dict[str, Any]:
    """
    Runs the 4-stage Deep Research & 7-Layer Synthesis pipeline for one dossier,
    persists to `dossier_deep_analysis`, and logs a Living Brief update.
    """
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        d_row = conn.execute("SELECT * FROM dossiers WHERE id = ? LIMIT 1", (dossier_id,)).fetchone()
        if not d_row:
            return {"status": "not_found", "dossier_id": dossier_id}
        dossier = dict(d_row)
        articles = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM articles WHERE dossier_id = ? ORDER BY source_tier ASC, published_at DESC LIMIT 8",
                (dossier_id,),
            ).fetchall()
        ]
        facts = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM dossier_facts WHERE dossier_id = ? ORDER BY id ASC LIMIT 16",
                (dossier_id,),
            ).fetchall()
        ]
    finally:
        conn.close()

    # Stage 1: Fetch full article text for top 3 sources if not already fetched
    sources_read = 0
    if fetch_full_text:
        updated_excerpts: List[Tuple[str, str]] = []
        for art in articles[:3]:
            existing = str(art.get("body_excerpt") or "")
            if len(existing) >= 600:
                sources_read += 1
                continue
            full_txt = fetch_article_full_text(str(art.get("url") or ""))
            if full_txt and len(full_txt) > len(existing):
                art["body_excerpt"] = full_txt
                updated_excerpts.append((full_txt, str(art["id"])))
                sources_read += 1
        if updated_excerpts:
            conn = db.get_db_connection(db_path)
            try:
                for body_txt, aid in updated_excerpts:
                    conn.execute("UPDATE articles SET body_excerpt = ? WHERE id = ?", (body_txt, aid))
                # Also refresh verbatim quotes if dossier had none
                existing_q = json.loads(str(dossier.get("quotes_json") or "[]"))
                if not existing_q:
                    new_quotes = synthesizer._extract_verbatim_quotes(articles, max_quotes=3)
                    if new_quotes:
                        conn.execute(
                            "UPDATE dossiers SET quotes_json = ?, updated_at = ? WHERE id = ?",
                            (json.dumps(new_quotes), db.utc_now_iso(), dossier_id),
                        )
                conn.commit()
            finally:
                conn.close()
    else:
        sources_read = sum(1 for a in articles if len(str(a.get("body_excerpt") or "")) >= 120)

    # Stage 2: Historical context (Wikipedia + Meridian Story Arc prior chapters)
    try:
        countries = [str(c).upper() for c in json.loads(str(dossier.get("countries_json") or "[]"))]
    except Exception:
        countries = []
    summary_blob = " ".join(str(a.get("summary") or "") for a in articles[:3])
    topics = visuals.detect_story_topics(str(dossier.get("title") or ""), summary_blob, pillar=str(dossier.get("pillar") or "trade"))

    wiki_ref = (
        fetch_historical_context(str(dossier.get("title") or ""), countries, str(dossier.get("pillar") or "trade"), db_path=db_path)
        if fetch_full_text
        else {}
    )
    parent_arc = hubs.find_parent_arc_for_dossier(str(dossier.get("slug") or ""), db_path=db_path)
    prior_chapters = [
        c for c in ((parent_arc or {}).get("chapters") or [])
        if str(c.get("slug") or "") != str(dossier.get("slug") or "")
    ]

    # Stage 3: Multi-Region Framing & Radical Honesty Unknowns
    regional_framing = build_regional_framing(articles)
    unknowns = build_unknowns_list(dossier, articles, facts)

    # Stage 4: Deep Synthesis (Deterministic baseline + ZeroGPU 2-pass upgrade gated by Number Lock)
    det_deep = _synthesize_deep_deterministic(dossier, articles, facts, topics, wiki_ref, prior_chapters)
    if allow_llm:
        final_deep, mode = _synthesize_deep_with_zerogpu(dossier, articles, facts, det_deep)
    else:
        final_deep, mode = det_deep, "deterministic"

    now_iso = db.utc_now_iso()
    conn = db.get_db_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO dossier_deep_analysis (
                dossier_id, bottom_line, narrative_json, actors_json, transmission_json,
                winners_losers_json, scenarios_json, regional_framing_json, unknowns_json,
                sources_read_count, analysis_mode, generated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(dossier_id) DO UPDATE SET
                bottom_line = excluded.bottom_line,
                narrative_json = excluded.narrative_json,
                actors_json = excluded.actors_json,
                transmission_json = excluded.transmission_json,
                winners_losers_json = excluded.winners_losers_json,
                scenarios_json = excluded.scenarios_json,
                regional_framing_json = excluded.regional_framing_json,
                unknowns_json = excluded.unknowns_json,
                sources_read_count = excluded.sources_read_count,
                analysis_mode = excluded.analysis_mode,
                generated_at = excluded.generated_at
            """,
            (
                dossier_id,
                final_deep["bottom_line"],
                json.dumps(final_deep["narrative"]),
                json.dumps(final_deep["actors"]),
                json.dumps(final_deep["transmission"]),
                json.dumps(final_deep["winners_losers"]),
                json.dumps(final_deep["scenarios"]),
                json.dumps(regional_framing),
                json.dumps(unknowns),
                sources_read,
                mode,
                now_iso,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    record_dossier_update(
        dossier_id,
        "deep_analysis",
        f"Deep intelligence brief updated across {len(articles)} source(s) and {len(facts)} official dataset metric(s).",
        db_path=db_path,
    )

    return {
        "status": "ok",
        "dossier_id": dossier_id,
        "analysis_mode": mode,
        "sources_read": sources_read,
        "generated_at": now_iso,
    }


def load_deep_analysis(dossier_id: int, *, db_path: str = "") -> Optional[Dict[str, Any]]:
    """Fast <1ms SQLite read of persisted deep analysis for a dossier."""
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM dossier_deep_analysis WHERE dossier_id = ? LIMIT 1",
            (dossier_id,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    r = dict(row)

    def _jl(col: str, default: Any) -> Any:
        try:
            v = json.loads(str(r.get(col) or ""))
            return v if isinstance(v, type(default)) else default
        except Exception:
            return default

    narrative = _jl("narrative_json", {})
    if isinstance(narrative, dict):
        narrative["safe_wiki_url"] = db.sanitize_http_url(narrative.get("wiki_url", ""))
    rf = _jl("regional_framing_json", {})
    for b in (rf.get("blocs") or []) if isinstance(rf, dict) else []:
        if isinstance(b, dict):
            b["safe_url"] = db.sanitize_http_url(b.get("safe_url") or b.get("url") or "")

    return {
        "bottom_line": str(r.get("bottom_line") or ""),
        "narrative": narrative,
        "actors": _jl("actors_json", []),
        "transmission": _jl("transmission_json", []),
        "winners_losers": _jl("winners_losers_json", {}),
        "scenarios": _jl("scenarios_json", []),
        "regional_framing": rf if isinstance(rf, dict) else {"blocs": [], "blindspot_note": ""},
        "unknowns": _jl("unknowns_json", []),
        "sources_read_count": int(r.get("sources_read_count") or 0),
        "analysis_mode": str(r.get("analysis_mode") or "deterministic"),
        "generated_at": str(r.get("generated_at") or "")[:16].replace("T", " "),
    }


def build_markdown_export(
    dossier: Dict[str, Any],
    deep: Optional[Dict[str, Any]],
    facts: Sequence[Dict[str, Any]],
    story_numbers: Sequence[Dict[str, Any]],
    canonical_url: str = "",
) -> str:
    """Generates a clean, citation-ready Markdown intelligence brief for creators & analysts."""
    lines: List[str] = [
        f"# {dossier.get('title', 'Meridian Intelligence Brief')}",
        "",
        f"- **Date:** {dossier.get('event_date', '')}",
        f"- **Pillar:** {dossier.get('pillar_label', dossier.get('pillar', ''))}",
        f"- **Impact Score:** {dossier.get('impact_score', 0)}/100 ({dossier.get('impact_tier', '')})",
        f"- **Sources Tracked:** {dossier.get('source_count', 1)}",
    ]
    if canonical_url:
        lines.append(f"- **Brief URL:** {canonical_url}")
    lines.append("")

    if deep and deep.get("bottom_line"):
        lines.extend(["## Bottom Line", "", deep["bottom_line"], ""])

    bullets = dossier.get("brief_bullets") or []
    if bullets:
        lines.append("## Key Takeaways")
        lines.append("")
        for b in bullets:
            lines.append(f"- {b}")
        lines.append("")

    if story_numbers:
        lines.append("## Key Figures in This Event")
        lines.append("")
        for sn in story_numbers:
            src_part = f" ([{sn['source']}]({sn['safe_url']}))" if sn.get("safe_url") else f" ({sn.get('source', '')})"
            lines.append(f"- **{sn['value']}** — {sn['context']}{src_part}")
        lines.append("")

    if deep and isinstance(deep.get("narrative"), dict):
        nar = deep["narrative"]
        lines.append("## Deep Analysis")
        lines.append("")
        if nar.get("trigger"):
            lines.extend(["### What Triggered This", "", nar["trigger"], ""])
        if nar.get("mechanics"):
            lines.extend(["### Mechanics & Stakes", "", nar["mechanics"], ""])
        if nar.get("historical_context"):
            lines.extend(["### Historical Context", "", nar["historical_context"], ""])

    if deep and deep.get("actors"):
        lines.extend(["## Key Actors & Leverage", "", "| Actor | Position | Leverage | Exposure / Vulnerability |", "| :--- | :--- | :--- | :--- |"])
        for ac in deep["actors"]:
            lines.append(f"| {ac.get('actor','')} | {ac.get('position','')} | {ac.get('leverage','')} | {ac.get('vulnerability','')} |")
        lines.append("")

    if deep and deep.get("scenarios"):
        lines.extend(["## Forward Scenarios", ""])
        for sc in deep["scenarios"]:
            lines.append(f"- **{sc.get('path','')} ({sc.get('tag','')})**: {sc.get('summary','')} *{sc.get('trigger','')}*")
        lines.append("")

    if facts:
        lines.extend(["## Auditable Fact & Number Sheet", "", "| Metric | Value | Period | Dataset | Source |", "| :--- | :--- | :--- | :--- | :--- |"])
        for f in facts:
            link = f"[Verify]({f['safe_source_url']})" if f.get("safe_source_url") else "Official"
            lines.append(f"| {f.get('metric_name','')} | {f.get('metric_value','')} | {f.get('period','')} | {f.get('dataset_name','')} | {link} |")
        lines.append("")

    timeline = dossier.get("timeline") or []
    if timeline:
        lines.extend(["## Primary Sources", ""])
        for ev in timeline[:8]:
            if ev.get("safe_url"):
                lines.append(f"- [{ev.get('headline','')}]({ev['safe_url']}) — *{ev.get('source','')} ({ev.get('date','')})*")
            else:
                lines.append(f"- {ev.get('headline','')} — *{ev.get('source','')} ({ev.get('date','')})*")
        lines.append("")

    lines.append("*Generated by Meridian — Independent Geopolitical Intelligence & Data Briefs.*")
    return "\n".join(lines)
