"""
Meridian — Configuration, Pillar Taxonomy, Country Registry & Tier-1 RSS Sources.
"""

import os
from typing import Dict, List, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DEFAULT_DB_PATH = os.path.join(DATA_DIR, "meridian.db")

# Honest User-Agent (verified 200 OK against IMF DataMapper, World Bank v2, UN Comtrade, OFAC SLS)
USER_AGENT = os.getenv(
    "MERIDIAN_USER_AGENT",
    "Meridian/1.0 (+https://github.com/extrovertnerd/meridian)",
)

# Rate limits & abuse guards (100% free V1, clean per-user limits)
MAX_WATCHES_PER_USER = int(os.getenv("MERIDIAN_MAX_WATCHES_PER_USER", "5"))
WATCH_POST_RATE_LIMIT_PER_HOUR = int(os.getenv("MERIDIAN_WATCH_RATE_LIMIT", "15"))

# Local LLM config (downloaded & loaded asynchronously by background worker in Phase 3)
LLM_MODEL_REPO = os.getenv("MERIDIAN_LLM_REPO", "Qwen/Qwen2.5-3B-Instruct-GGUF")
LLM_MODEL_FILE = os.getenv("MERIDIAN_LLM_FILE", "qwen2.5-3b-instruct-q4_k_m.gguf")
LLM_ENABLED = os.getenv("MERIDIAN_LLM_ENABLED", "false").lower() == "true"

# Free, cookie-free Cloudflare Web Analytics beacon token (disabled automatically in tests)
CF_ANALYTICS_TOKEN = os.getenv("CF_ANALYTICS_TOKEN", "b88409f6dbed40d4af08195464f0f360").strip()


def get_db_path(override: str = "") -> str:
    """Resolves active SQLite path and enforces the loud test-DB isolation guard."""
    raw = (override or os.getenv("MERIDIAN_DB_PATH") or DEFAULT_DB_PATH).strip()
    if os.getenv("MERIDIAN_TESTING", "").strip() == "1":
        assert_test_db_isolated(raw)
    return raw


def assert_test_db_isolated(db_path: str) -> None:
    """Fail loudly if any test ever resolves to the production data/meridian.db path."""
    resolved = os.path.realpath(os.path.abspath(db_path))
    prod_resolved = os.path.realpath(os.path.abspath(DEFAULT_DB_PATH))
    norm_slash = resolved.replace("\\", "/")
    if resolved == prod_resolved or norm_slash.endswith("/data/meridian.db"):
        raise RuntimeError(
            f"TEST DB GUARD TRIPPED: Refusing to touch production database at {resolved}. "
            "Tests must use an isolated temporary database path."
        )


# ---------------------------------------------------------------------------
# Focus Pillars for V1
# ---------------------------------------------------------------------------
PILLARS: Dict[str, Dict[str, object]] = {
    "trade": {
        "label": "Trade, Tariffs & Supply Chains",
        "short": "Trade & Tariffs",
        "keywords": (
            "tariff", "tariffs", "trade", "export", "exports", "import", "imports",
            "wto", "customs", "duty", "duties", "semiconductor", "supply chain",
            "chip ban", "export control", "dumping", "fta", "trade deal", "ustr",
            "port", "shipping", "freight", "manufacturing", "rare earth", "critical mineral",
        ),
    },
    "energy": {
        "label": "Energy, Oil, LNG & Commodities",
        "short": "Energy & Commodities",
        "keywords": (
            "oil", "crude", "brent", "wti", "opec", "lng", "natural gas", "pipeline",
            "energy", "refinery", "petroleum", "coal", "uranium", "nuclear",
            "solar", "lithium", "copper", "wheat", "grain", "fertilizer", "commodity",
            "hormuz", "red sea", "suez", "tanker", "barrel", "megawatt", "power grid",
        ),
    },
    "sanctions": {
        "label": "Sanctions, Currency & Sovereign Debt",
        "short": "Sanctions & Currency",
        "keywords": (
            "sanction", "sanctions", "ofac", "sdn", "asset freeze", "embargo",
            "swift", "de-dollar", "currency", "rupee", "yuan", "renminbi", "dollar",
            "euro", "central bank", "interest rate", "inflation", "sovereign debt",
            "imf", "world bank", "default", "bailout", "forex", "reserves", "ecb",
            "federal reserve", "fed ", "bond yield", "capital control",
        ),
    },
    "defense": {
        "label": "Defense, Treaties & Regional Flashpoints",
        "short": "Defense & Flashpoints",
        "keywords": (
            "defense", "defence", "defence production", "defense production",
            "defence minister", "defense minister", "military", "nato", "quad", "aukus", "treaty",
            "missile", "navy", "naval", "airspace", "border", "ceasefire", "conflict",
            "troops", "deployment", "south china sea", "taiwan strait", "indo-pacific",
            "ladakh", "arunachal", "ukraine", "gaza", "iran", "north korea",
            "security pact", "arms deal", "arms transfer", "submarine", "fighter jet",
            "un security council", "joint military", "defense pact", "defence pact",
        ),
    },
}

VALID_PILLARS: Tuple[str, ...] = tuple(PILLARS.keys())

# ---------------------------------------------------------------------------
# Country & Bloc Registry (ISO3 -> metadata + aliases for deterministic tagging)
# ---------------------------------------------------------------------------
COUNTRY_REGISTRY: Dict[str, Dict[str, object]] = {
    "IND": {"name": "India", "region": "INDO_PACIFIC", "currency": "INR", "comtrade": "699", "aliases": ("india", "indian", "new delhi", "modi", "rbi", "rupee")},
    "USA": {"name": "United States", "region": "US", "currency": "USD", "comtrade": "842", "aliases": ("united states", "u.s.", "u.s.a.", "washington", "white house", "pentagon", "ustr", "ofac", "federal reserve", "american")},
    "CHN": {"name": "China", "region": "INDO_PACIFIC", "currency": "CNY", "comtrade": "156", "aliases": ("china", "chinese", "beijing", "prc", "pboc", "yuan", "renminbi")},
    "EUR": {"name": "European Union", "region": "EU", "currency": "EUR", "comtrade": "97", "aliases": ("european union", "eu ", "brussels", "eurozone", "ecb", "european commission")},
    "RUS": {"name": "Russia", "region": "EURASIA", "currency": "RUB", "comtrade": "643", "aliases": ("russia", "russian", "moscow", "kremlin", "gazprom")},
    "JPN": {"name": "Japan", "region": "INDO_PACIFIC", "currency": "JPY", "comtrade": "392", "aliases": ("japan", "japanese", "tokyo", "yen", "boj")},
    "KOR": {"name": "South Korea", "region": "INDO_PACIFIC", "currency": "KRW", "comtrade": "410", "aliases": ("south korea", "seoul", "korean")},
    "TWN": {"name": "Taiwan", "region": "INDO_PACIFIC", "currency": "TWD", "comtrade": "490", "aliases": ("taiwan", "taipei", "taiwan strait", "tsmc")},
    "AUS": {"name": "Australia", "region": "INDO_PACIFIC", "currency": "AUD", "comtrade": "36", "aliases": ("australia", "canberra", "australian", "aukus")},
    "GBR": {"name": "United Kingdom", "region": "EU", "currency": "GBP", "comtrade": "826", "aliases": ("united kingdom", "britain", "british", "london", "uk ")},
    "DEU": {"name": "Germany", "region": "EU", "currency": "EUR", "comtrade": "276", "aliases": ("germany", "german", "berlin")},
    "FRA": {"name": "France", "region": "EU", "currency": "EUR", "comtrade": "251", "aliases": ("france", "french", "paris")},
    "SAU": {"name": "Saudi Arabia", "region": "MENA", "currency": "SAR", "comtrade": "682", "aliases": ("saudi arabia", "riyadh", "aramco", "saudi")},
    "IRN": {"name": "Iran", "region": "MENA", "currency": "IRR", "comtrade": "364", "aliases": ("iran", "iranian", "tehran", "hormuz")},
    "ISR": {"name": "Israel", "region": "MENA", "currency": "ILS", "comtrade": "376", "aliases": ("israel", "israeli", "jerusalem", "tel aviv")},
    "ARE": {"name": "UAE", "region": "MENA", "currency": "AED", "comtrade": "784", "aliases": ("uae", "united arab emirates", "abu dhabi", "dubai")},
    "QAT": {"name": "Qatar", "region": "MENA", "currency": "QAR", "comtrade": "634", "aliases": ("qatar", "doha", "qatarenergy")},
    "UKR": {"name": "Ukraine", "region": "EURASIA", "currency": "UAH", "comtrade": "804", "aliases": ("ukraine", "ukrainian", "kyiv")},
    "BRA": {"name": "Brazil", "region": "AMERICAS", "currency": "BRL", "comtrade": "76", "aliases": ("brazil", "brazilian", "brasilia")},
    "CAN": {"name": "Canada", "region": "AMERICAS", "currency": "CAD", "comtrade": "124", "aliases": ("canada", "canadian", "ottawa")},
    "MEX": {"name": "Mexico", "region": "AMERICAS", "currency": "MXN", "comtrade": "484", "aliases": ("mexico", "mexican", "mexico city")},
    "VNM": {"name": "Vietnam", "region": "INDO_PACIFIC", "currency": "VND", "comtrade": "704", "aliases": ("vietnam", "hanoi", "vietnamese")},
    "IDN": {"name": "Indonesia", "region": "INDO_PACIFIC", "currency": "IDR", "comtrade": "360", "aliases": ("indonesia", "jakarta", "indonesian")},
    "SGP": {"name": "Singapore", "region": "INDO_PACIFIC", "currency": "SGD", "comtrade": "702", "aliases": ("singapore",)},
    "PAK": {"name": "Pakistan", "region": "INDO_PACIFIC", "currency": "PKR", "comtrade": "586", "aliases": ("pakistan", "islamabad", "pakistani")},
    "BGD": {"name": "Bangladesh", "region": "INDO_PACIFIC", "currency": "BDT", "comtrade": "50", "aliases": ("bangladesh", "dhaka")},
    "TUR": {"name": "Turkey", "region": "MENA", "currency": "TRY", "comtrade": "792", "aliases": ("turkey", "turkiye", "ankara", "turkish")},
    "ZAF": {"name": "South Africa", "region": "AFRICA", "currency": "ZAR", "comtrade": "710", "aliases": ("south africa", "pretoria", "johannesburg")},
    "EGY": {"name": "Egypt", "region": "MENA", "currency": "EGP", "comtrade": "818", "aliases": ("egypt", "cairo", "suez")},
    "NOR": {"name": "Norway", "region": "EU", "currency": "NOK", "comtrade": "579", "aliases": ("norway", "oslo", "norwegian")},
}

# ---------------------------------------------------------------------------
# Impact Scoring Registries & ExtrovertNerd Tech-Geopolitics Crossover
# ---------------------------------------------------------------------------
MAJOR_POWERS = frozenset({
    "USA", "CHN", "IND", "EUR", "RUS", "JPN", "SAU", "IRN", "TWN",
    "GBR", "DEU", "FRA", "ISR", "UKR", "KOR", "AUS", "BRA", "ARE", "QAT",
})

CHOKEPOINTS = (
    "hormuz", "suez", "red sea", "bab el-mandeb", "malacca",
    "taiwan strait", "panama canal", "black sea", "south china sea", "bosphorus",
)

EXTROVERTNERD_BASE_URL = os.getenv(
    "EXTROVERTNERD_BASE_URL",
    "https://ravi486chauhan-new-gen-data.hf.space",
).rstrip("/")

TECH_GEO_KEYWORDS = (
    "semiconductor", "chip ban", "export control", "tariff", "sanction",
    "tsmc", "asml", "sovereign ai", "sovereign cloud", "nation-state",
    "cyberattack", "ransomware", "subsea cable", "satellite", "pentagon",
    "defense", "defence", "military", "rare earth", "critical mineral",
    "5g ban", "telecom ban", "eu ai act", "antitrust", "china", "india",
    "taiwan", "russia", "iran", "huawei", "smic", "bytedance",
)

# ---------------------------------------------------------------------------
# Live-Verified Tier-1 Official & Multi-Region RSS Feeds (50 Verified 200 OK)
# ---------------------------------------------------------------------------
RSS_FEEDS: List[Dict[str, object]] = [
    # Tier-1 Official Bodies, Central Banks & Multilaterals (12 feeds)
    {"name": "UN News", "url": "https://news.un.org/feed/subscribe/en/news/all/rss.xml", "tier": 1, "region": "GLOBAL", "default_pillar": "defense"},
    {"name": "WTO News", "url": "https://www.wto.org/library/rss/latest_news_e.xml", "tier": 1, "region": "GLOBAL", "default_pillar": "trade"},
    {"name": "Federal Reserve", "url": "https://www.federalreserve.gov/feeds/press_all.xml", "tier": 1, "region": "US", "default_pillar": "sanctions"},
    {"name": "European Central Bank", "url": "https://www.ecb.europa.eu/rss/press.html", "tier": 1, "region": "EU", "default_pillar": "sanctions"},
    {"name": "Bank of England", "url": "https://www.bankofengland.co.uk/rss/news", "tier": 1, "region": "EU", "default_pillar": "sanctions"},
    {"name": "Reserve Bank of India", "url": "https://www.rbi.org.in/pressreleases_rss.xml", "tier": 1, "region": "INDO_PACIFIC", "default_pillar": "sanctions"},
    {"name": "BIS Press Releases", "url": "https://www.bis.org/doclist/all_pressrels.rss", "tier": 1, "region": "GLOBAL", "default_pillar": "sanctions"},
    {"name": "US EIA Today in Energy", "url": "https://www.eia.gov/rss/todayinenergy.xml", "tier": 1, "region": "US", "default_pillar": "energy"},
    {"name": "IAEA Press", "url": "https://www.iaea.org/feeds/topnews", "tier": 1, "region": "GLOBAL", "default_pillar": "energy"},
    {"name": "EU Council Press", "url": "https://www.consilium.europa.eu/en/rss/pressreleases.ashx", "tier": 1, "region": "EU", "default_pillar": "sanctions"},
    {"name": "European Commission Press", "url": "https://ec.europa.eu/commission/presscorner/api/rss?language=en", "tier": 1, "region": "EU", "default_pillar": "trade"},
    {"name": "UK FCDO", "url": "https://www.gov.uk/government/organisations/foreign-commonwealth-development-office.atom", "tier": 1, "region": "EU", "default_pillar": "defense"},
    # United States & Americas (6 feeds)
    {"name": "NPR World", "url": "https://feeds.npr.org/1004/rss.xml", "tier": 2, "region": "US", "default_pillar": "defense"},
    {"name": "PBS NewsHour World", "url": "https://www.pbs.org/newshour/feeds/rss/world", "tier": 2, "region": "US", "default_pillar": "defense"},
    {"name": "War on the Rocks", "url": "https://warontherocks.com/feed/", "tier": 2, "region": "US", "default_pillar": "defense"},
    {"name": "Foreign Policy", "url": "https://foreignpolicy.com/feed/", "tier": 2, "region": "US", "default_pillar": "defense"},
    {"name": "Supply Chain Dive", "url": "https://www.supplychaindive.com/feeds/news/", "tier": 2, "region": "US", "default_pillar": "trade"},
    {"name": "Buenos Aires Herald", "url": "https://buenosairesherald.com/feed", "tier": 2, "region": "AMERICAS", "default_pillar": "trade"},
    {"name": "Foreign Affairs", "url": "https://www.foreignaffairs.com/rss.xml", "tier": 2, "region": "GLOBAL", "default_pillar": "defense"},
    {"name": "Atlantic Council", "url": "https://www.atlanticcouncil.org/feed/", "tier": 2, "region": "US", "default_pillar": "defense"},
    {"name": "Crisis Group", "url": "https://www.crisisgroup.org/rss.xml", "tier": 2, "region": "GLOBAL", "default_pillar": "defense"},
    {"name": "Breaking Defense", "url": "https://breakingdefense.com/feed/", "tier": 2, "region": "US", "default_pillar": "defense"},
    # India & Indo-Pacific (11 feeds)
    {"name": "The Hindu International", "url": "https://www.thehindu.com/news/international/feeder/default.rss", "tier": 2, "region": "INDO_PACIFIC", "default_pillar": "defense"},
    {"name": "Indian Express World", "url": "https://indianexpress.com/section/world/feed/", "tier": 2, "region": "INDO_PACIFIC", "default_pillar": "defense"},
    {"name": "LiveMint News", "url": "https://www.livemint.com/rss/news", "tier": 2, "region": "INDO_PACIFIC", "default_pillar": "trade"},
    {"name": "Economic Times Economy", "url": "https://economictimes.indiatimes.com/news/economy/rssfeeds/1373380680.cms", "tier": 2, "region": "INDO_PACIFIC", "default_pillar": "trade"},
    {"name": "Nikkei Asia", "url": "https://asia.nikkei.com/rss/feed/nar", "tier": 2, "region": "INDO_PACIFIC", "default_pillar": "trade"},
    {"name": "South China Morning Post", "url": "https://www.scmp.com/rss/91/feed", "tier": 2, "region": "INDO_PACIFIC", "default_pillar": "trade"},
    {"name": "Channel NewsAsia World", "url": "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml&category=6311", "tier": 2, "region": "INDO_PACIFIC", "default_pillar": "trade"},
    {"name": "The Diplomat", "url": "https://thediplomat.com/feed/", "tier": 2, "region": "INDO_PACIFIC", "default_pillar": "defense"},
    {"name": "Lowy Institute Interpreter", "url": "https://www.lowyinstitute.org/the-interpreter/rss.xml", "tier": 2, "region": "INDO_PACIFIC", "default_pillar": "defense"},
    {"name": "Japan Times", "url": "https://www.japantimes.co.jp/feed/", "tier": 2, "region": "INDO_PACIFIC", "default_pillar": "trade"},
    {"name": "Yonhap News", "url": "https://en.yna.co.kr/RSS/news.xml", "tier": 2, "region": "INDO_PACIFIC", "default_pillar": "defense"},
    # Shipping, Energy & Maritime Chokepoints (6 feeds)
    {"name": "gCaptain Maritime", "url": "https://gcaptain.com/feed/", "tier": 2, "region": "GLOBAL", "default_pillar": "trade"},
    {"name": "Hellenic Shipping News", "url": "https://www.hellenicshippingnews.com/feed/", "tier": 2, "region": "EU", "default_pillar": "trade"},
    {"name": "Splash247 Maritime", "url": "https://splash247.com/feed/", "tier": 2, "region": "GLOBAL", "default_pillar": "trade"},
    {"name": "FreightWaves", "url": "https://www.freightwaves.com/news/feed", "tier": 2, "region": "US", "default_pillar": "trade"},
    {"name": "OilPrice", "url": "https://oilprice.com/rss/main", "tier": 2, "region": "GLOBAL", "default_pillar": "energy"},
    {"name": "Rigzone Energy", "url": "https://www.rigzone.com/news/rss/rigzone_latest.aspx", "tier": 2, "region": "US", "default_pillar": "energy"},
    # Europe, Eurasia, MENA & Global South (11 feeds)
    {"name": "BBC World", "url": "https://feeds.bbci.co.uk/news/world/rss.xml", "tier": 2, "region": "GLOBAL", "default_pillar": "defense"},
    {"name": "Deutsche Welle World", "url": "https://rss.dw.com/rdf/rss-en-world", "tier": 2, "region": "EU", "default_pillar": "defense"},
    {"name": "France 24", "url": "https://www.france24.com/en/rss", "tier": 2, "region": "EU", "default_pillar": "defense"},
    {"name": "Euractiv", "url": "https://www.euractiv.com/feed/", "tier": 2, "region": "EU", "default_pillar": "trade"},
    {"name": "Bruegel Policy", "url": "https://www.bruegel.org/rss.xml", "tier": 2, "region": "EU", "default_pillar": "sanctions"},
    {"name": "The Moscow Times", "url": "https://www.themoscowtimes.com/rss/news", "tier": 2, "region": "EURASIA", "default_pillar": "sanctions"},
    {"name": "Kyiv Post", "url": "https://www.kyivpost.com/feed", "tier": 2, "region": "EURASIA", "default_pillar": "defense"},
    {"name": "Al Jazeera", "url": "https://www.aljazeera.com/xml/rss/all.xml", "tier": 2, "region": "MENA", "default_pillar": "energy"},
    {"name": "Middle East Eye", "url": "https://www.middleeasteye.net/rss", "tier": 2, "region": "MENA", "default_pillar": "defense"},
    {"name": "The National UAE", "url": "https://www.thenationalnews.com/arc/outboundfeeds/rss/?outputType=xml", "tier": 2, "region": "MENA", "default_pillar": "energy"},
    {"name": "Africanews", "url": "https://www.africanews.com/feed/rss", "tier": 2, "region": "AFRICA", "default_pillar": "defense"},
]
