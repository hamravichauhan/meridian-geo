/**
 * Meridian — 4-Layer Cloudflare Edge Anti-Scraping Shield, WAF & True SWR Cache Worker
 * Layers:
 *   1. Browser Header Integrity Check (catches spoofed Chrome/Safari/Firefox scripts missing Accept-Language)
 *   2. Invisible Honeypot Auto-Ban (/_internal/* -> 1-hour IP ban; disallowed in robots.txt for search engines)
 *   3. Edge HMAC-SHA256 HttpOnly SameSite=Strict Session Token (_m_tok) required on all internal JSON/Markdown APIs
 *   4. Smart Brief/Compare Velocity Escalation (>20 content pages/min -> 15-min cooldown) + 5/hr export.md cap
 *   + Full WAF (SQLi/XSS/LFI/Log4Shell/method/size caps), /gradio lockdown, header fingerprint stripping & True SWR cache
 */

const DEFAULT_ORIGIN = "https://ravi486chauhan-extrovertnerd-geo.hf.space";
const ALLOWED_METHODS = new Set(["GET", "HEAD", "POST", "OPTIONS"]);
const MAX_POST_BYTES = 65536;
const MAX_QUERY_LEN = 512;

const PROBE_PARTS = [
  "/.env", "/.git", "/.aws", "/wp-admin", "/wp-login", "/wp-content",
  "/xmlrpc.php", "/phpmyadmin", "/config.php", "/cgi-bin/", "..", "%2e%2e",
];

const WAF_ATTACK_PATTERNS = [
  "<script", "%3cscript", "javascript:", "union select", "union%20select",
  "information_schema", "sleep(", "benchmark(", "/etc/passwd", "cmd.exe",
  "${jndi:", "base64_decode(", "../", "..\\",
];

const ALLOW_BOTS = [
  "googlebot", "google-inspectiontool", "google-site-verification", "googleother",
  "apis-google", "feedfetcher-google", "google-read-aloud", "storebot-google", "adsbot-google",
  "bingbot", "duckduckbot", "applebot",
  "whatsapp", "telegrambot", "twitterbot", "linkedinbot",
  "slackbot", "discordbot", "facebookexternalhit",
];

const BLOCK_SCRAPERS = [
  "gptbot", "chatgpt-user", "ccbot", "bytespider", "claudebot", "anthropic-ai",
  "perplexitybot", "amazonbot", "meta-externalagent", "google-extended",
  "scrapy", "headlesschrome", "phantomjs", "selenium", "playwright", "puppeteer",
  "python-requests", "python-urllib", "aiohttp", "httpx/", "go-http-client",
  "wget/", "libwww-perl", "ahrefsbot", "semrushbot", "mj12bot", "dotbot", "dataforseobot",
];

const IP_WINDOWS = new Map();
const BANNED_IPS = new Map(); // ip -> expiry epoch ms
const COOLDOWN_IPS = new Map(); // ip -> expiry epoch ms

function checkWindow(bucketKey, maxHits, windowMs) {
  if (!bucketKey) return true;
  const now = Date.now();
  const cutoff = now - windowMs;
  let arr = IP_WINDOWS.get(bucketKey);
  if (!arr) {
    if (IP_WINDOWS.size > 8000) IP_WINDOWS.clear();
    arr = [];
    IP_WINDOWS.set(bucketKey, arr);
  }
  while (arr.length && arr[0] < cutoff) arr.shift();
  if (arr.length >= maxHits) return false;
  arr.push(now);
  return true;
}

function isAllowedSearchOrSocialBot(ua) {
  return ALLOW_BOTS.some((b) => ua.includes(b));
}

function isBlockedScraper(ua) {
  if (!ua) return true;
  if (isAllowedSearchOrSocialBot(ua)) return false;
  return BLOCK_SCRAPERS.some((b) => ua.includes(b));
}

function isSpoofedBrowserRequest(request, ua, cleanPath) {
  if (isAllowedSearchOrSocialBot(ua)) return false;
  if (
    cleanPath.startsWith("/static/") ||
    cleanPath.startsWith("/og/") ||
    cleanPath === "/robots.txt" ||
    cleanPath === "/sitemap.xml" ||
    cleanPath === "/sitemap-v2.xml" ||
    cleanPath === "/favicon.ico"
  ) {
    return false;
  }
  const claimsBrowser = ua.includes("mozilla/5.0") || ua.includes("chrome/") || ua.includes("safari/") || ua.includes("firefox/");
  if (claimsBrowser && !request.headers.get("accept-language")) {
    return true;
  }
  return false;
}

function isVulnerabilityProbe(pathname) {
  const p = pathname.toLowerCase();
  return PROBE_PARTS.some((part) => p.includes(part));
}

function isWafAttack(pathname, search) {
  const blob = (pathname + search).toLowerCase();
  return WAF_ATTACK_PATTERNS.some((pat) => blob.includes(pat));
}

// HMAC-SHA256 Signed Short-Lived Edge Session Cookie (_m_tok)
let _cachedKeyStr = "";
let _cachedCryptoKey = null;

async function getHmacKey(secretStr) {
  if (_cachedCryptoKey && _cachedKeyStr === secretStr) return _cachedCryptoKey;
  const enc = new TextEncoder();
  _cachedCryptoKey = await crypto.subtle.importKey(
    "raw",
    enc.encode(secretStr),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign", "verify"]
  );
  _cachedKeyStr = secretStr;
  return _cachedCryptoKey;
}

function toHex(buf) {
  return Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function signSessionToken(secretStr, ip, ua) {
  const exp = Math.floor(Date.now() / 1000) + 1800; // 30 minutes
  const msg = `${exp}|${ip}|${ua.slice(0, 64)}`;
  const key = await getHmacKey(secretStr);
  const sig = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(msg));
  return `${exp}.${toHex(sig).slice(0, 32)}`;
}

async function verifySessionToken(cookieHeader, secretStr, ip, ua) {
  if (!cookieHeader || !secretStr) return false;
  const match = cookieHeader.match(/(?:^|;\s*)_m_tok=([0-9]+\.[a-f0-9]{32})(?:;|$)/);
  if (!match) return false;
  const parts = match[1].split(".");
  const exp = parseInt(parts[0], 10);
  const sigHex = parts[1];
  if (!exp || exp < Math.floor(Date.now() / 1000)) return false;
  const msg = `${exp}|${ip}|${ua.slice(0, 64)}`;
  const key = await getHmacKey(secretStr);
  const expectedBuf = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(msg));
  const expectedHex = toHex(expectedBuf).slice(0, 32);
  if (expectedHex.length !== sigHex.length) return false;
  let diff = 0;
  for (let i = 0; i < expectedHex.length; i++) {
    diff |= expectedHex.charCodeAt(i) ^ sigHex.charCodeAt(i);
  }
  return diff === 0;
}

function cacheTtlForPath(pathname) {
  if (pathname.startsWith("/static/") || pathname.startsWith("/og/")) return 604800;
  if (pathname === "/compare" || pathname.startsWith("/compare/")) return 600;
  if (
    pathname === "/sitemap.xml" ||
    pathname === "/sitemap-v2.xml" ||
    pathname === "/robots.txt" ||
    pathname === "/rss.xml" ||
    pathname === "/daily.xml" ||
    pathname === "/feed.json"
  ) {
    return 300;
  }
  if (
    pathname === "/health" ||
    pathname === "/api/v1/health" ||
    pathname.startsWith("/api/v1/watcher")
  ) {
    return 0;
  }
  if (pathname.startsWith("/api/v1/charts/")) return 1800;
  if (pathname === "/") return 120;
  return 300;
}

function buildOriginHeaders(request, originHost, edgeUrl) {
  const headers = new Headers(request.headers);
  headers.set("Host", originHost);
  headers.set("X-Forwarded-Host", edgeUrl.host);
  headers.set("X-Forwarded-Proto", "https");
  const cfIp = request.headers.get("CF-Connecting-IP");
  if (cfIp) {
    headers.set("X-Forwarded-For", cfIp);
    headers.set("X-Real-IP", cfIp);
  }
  headers.delete("cf-connecting-ip");
  headers.delete("cf-ray");
  headers.delete("cf-visitor");
  return headers;
}

function rewriteResponseHeaders(origResp, originHost, edgeUrl, cacheStatus, ttl) {
  const headers = new Headers(origResp.headers);
  const loc = headers.get("Location");
  if (loc) {
    try {
      const locUrl = new URL(loc, `https://${originHost}`);
      if (locUrl.host === originHost) {
        locUrl.protocol = edgeUrl.protocol;
        locUrl.host = edgeUrl.host;
        headers.set("Location", locUrl.toString());
      }
    } catch (_) {}
  }
  headers.delete("Link");
  headers.delete("x-proxied-replica");
  headers.delete("x-proxied-path");
  headers.delete("x-request-id");
  headers.delete("access-control-expose-headers");

  headers.set("Strict-Transport-Security", "max-age=31536000; includeSubDomains");
  headers.set("X-Content-Type-Options", "nosniff");
  headers.set("Referrer-Policy", "strict-origin-when-cross-origin");
  headers.set("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()");
  headers.set("X-Permitted-Cross-Domain-Policies", "none");
  headers.set("X-Meridian-Edge-Cache", cacheStatus);

  if (ttl > 0 && origResp.status === 200) {
    headers.delete("Set-Cookie");
    headers.set("Vary", "Accept-Encoding");
    headers.set("X-Meridian-Cached-At", String(Date.now()));
    const storeTtl = ttl >= 86400 ? ttl : ttl * 6;
    headers.set(
      "Cache-Control",
      ttl >= 86400
        ? `public, max-age=${ttl}, immutable`
        : `public, max-age=${ttl}, s-maxage=${storeTtl}, stale-while-revalidate=${storeTtl}`
    );
  } else {
    headers.set("Cache-Control", "no-store");
  }
  return headers;
}

async function maybeAttachSessionCookie(headers, request, secretStr, clientIp, ua, cleanPath) {
  if (!secretStr || !clientIp || isAllowedSearchOrSocialBot(ua)) return;
  const ct = (headers.get("content-type") || "").toLowerCase();
  if (!ct.includes("text/html") || cleanPath.startsWith("/embed/")) return;
  const existing = request.headers.get("cookie") || "";
  const valid = await verifySessionToken(existing, secretStr, clientIp, ua);
  if (!valid) {
    const tok = await signSessionToken(secretStr, clientIp, ua);
    headers.append("Set-Cookie", `_m_tok=${tok}; Path=/; HttpOnly; SameSite=Strict; Secure; Max-Age=1800`);
  }
}

async function fetchAndStore(originUrl, init, cache, cacheKey, originHost, edgeUrl, ttl) {
  const origResp = await fetch(originUrl.toString(), init);
  if (origResp.status === 200 && cacheKey && ttl > 0) {
    const respHeaders = rewriteResponseHeaders(origResp, originHost, edgeUrl, "MISS", ttl);
    const cacheableResp = new Response(origResp.body, {
      status: origResp.status,
      statusText: origResp.statusText,
      headers: respHeaders,
    });
    await cache.put(cacheKey, cacheableResp.clone());
    return cacheableResp;
  }
  return origResp;
}

export default {
  async fetch(request, env, ctx) {
    const method = request.method.toUpperCase();
    if (!ALLOWED_METHODS.has(method)) {
      return new Response("Method not allowed", { status: 405, headers: { "Cache-Control": "no-store" } });
    }

    const edgeUrl = new URL(request.url);
    const cleanPath = edgeUrl.pathname.replace(/^\/+/, "/");
    const clientIp = request.headers.get("CF-Connecting-IP") || "";
    const ua = (request.headers.get("user-agent") || "").trim().toLowerCase();
    const isHealth = cleanPath === "/health" || cleanPath === "/api/v1/health";
    const hmacSecret = (env && env.MERIDIAN_HMAC_SECRET) ? String(env.MERIDIAN_HMAC_SECRET) : "";

    // Layer 2A: Check 1-hour Honeypot IP Ban List
    if (!isHealth && clientIp && BANNED_IPS.has(clientIp)) {
      if (BANNED_IPS.get(clientIp) > Date.now()) {
        return new Response("Access restricted due to automated crawling.", { status: 403, headers: { "Cache-Control": "no-store" } });
      }
      BANNED_IPS.delete(clientIp);
    }

    // Layer 2B: Invisible Honeypot Trap (/_internal/* -> instant 1-hour IP ban)
    if (cleanPath.startsWith("/_internal/")) {
      if (clientIp && !isAllowedSearchOrSocialBot(ua)) {
        if (BANNED_IPS.size > 5000) BANNED_IPS.clear();
        BANNED_IPS.set(clientIp, Date.now() + 3600000);
      }
      return new Response("Forbidden", { status: 403, headers: { "Cache-Control": "no-store" } });
    }

    if (edgeUrl.search.length > MAX_QUERY_LEN) {
      return new Response("Query string too long", { status: 414, headers: { "Cache-Control": "no-store" } });
    }

    // Lockdown internal /gradio & vulnerability probes
    if (cleanPath === "/gradio" || cleanPath.startsWith("/gradio/") || isVulnerabilityProbe(cleanPath)) {
      return new Response("Not found", { status: 404, headers: { "Cache-Control": "no-store" } });
    }

    if (isWafAttack(cleanPath, edgeUrl.search)) {
      return new Response("Blocked by security policy.", { status: 403, headers: { "Cache-Control": "no-store" } });
    }

    if (method === "POST") {
      const cl = parseInt(request.headers.get("content-length") || "0", 10);
      if (cl > MAX_POST_BYTES) {
        return new Response("Payload too large", { status: 413, headers: { "Cache-Control": "no-store" } });
      }
    }

    if (cleanPath === "/googlef2c100309c10b322.html") {
      return new Response("google-site-verification: googlef2c100309c10b322.html", {
        status: 200,
        headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "public, max-age=86400" },
      });
    }

    const isPublicSeo =
      cleanPath === "/robots.txt" ||
      cleanPath === "/sitemap.xml" ||
      cleanPath === "/sitemap-v2.xml" ||
      cleanPath === "/googlef2c100309c10b322.html";

    // Layer 1: Block known scrapers AND spoofed Chrome/Safari/Firefox headers missing Accept-Language
    if (!isHealth && !isPublicSeo && (isBlockedScraper(ua) || isSpoofedBrowserRequest(request, ua, cleanPath))) {
      return new Response("Automated scraping is not permitted.", {
        status: 403,
        headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
      });
    }

    // Layer 3: Strict HMAC-SHA256 Signed Cookie (_m_tok) + Same-Origin guard on internal APIs & Markdown exports
    if (cleanPath.startsWith("/api/v1/") && !isHealth && !cleanPath.startsWith("/api/v1/charts/")) {
      const fetchSite = (request.headers.get("sec-fetch-site") || "").toLowerCase();
      const referer = request.headers.get("referer") || "";
      const sameOriginRef = referer.startsWith(edgeUrl.origin + "/") || referer === edgeUrl.origin;
      if (fetchSite !== "same-origin" && !sameOriginRef) {
        return new Response(JSON.stringify({ detail: "Direct API harvesting is not permitted." }), {
          status: 403,
          headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
        });
      }
      if (hmacSecret) {
        const tokOk = await verifySessionToken(request.headers.get("cookie") || "", hmacSecret, clientIp, ua);
        if (!tokOk) {
          return new Response(JSON.stringify({ detail: "Valid browser session required. Reload the page and retry." }), {
            status: 403,
            headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
          });
        }
      }
      if (cleanPath.endsWith("/export.md") && !checkWindow("exp:" + clientIp, 5, 3600000)) {
        return new Response(JSON.stringify({ detail: "Markdown export limit reached (5 per hour)." }), {
          status: 429,
          headers: { "Content-Type": "application/json; charset=utf-8", "Retry-After": "3600", "Cache-Control": "no-store" },
        });
      }
    }

    // Layer 4: Smart Velocity Escalation (>20 brief/compare/country pages in 60s -> 15-min cooldown)
    if (!isHealth && !isAllowedSearchOrSocialBot(ua)) {
      if (clientIp && COOLDOWN_IPS.has(clientIp)) {
        if (COOLDOWN_IPS.get(clientIp) > Date.now()) {
          return new Response("Unusual browsing speed detected. Please wait 15 minutes.", {
            status: 429,
            headers: { "Retry-After": "900", "Cache-Control": "no-store" },
          });
        }
        COOLDOWN_IPS.delete(clientIp);
      }
      const isContentRoute =
        cleanPath.startsWith("/brief/") ||
        cleanPath.startsWith("/compare") ||
        cleanPath.startsWith("/country/");
      if (isContentRoute && !checkWindow("content:" + clientIp, 20, 60000)) {
        if (COOLDOWN_IPS.size > 5000) COOLDOWN_IPS.clear();
        COOLDOWN_IPS.set(clientIp, Date.now() + 900000);
        return new Response("Unusual browsing speed detected. Please wait 15 minutes.", {
          status: 429,
          headers: { "Retry-After": "900", "Cache-Control": "no-store" },
        });
      }
      if (!checkWindow("all:" + clientIp, 60, 60000)) {
        return new Response("Too many requests. Please slow down.", {
          status: 429,
          headers: { "Retry-After": "60", "Cache-Control": "no-store" },
        });
      }
      if (method === "POST" && !checkWindow("post:" + clientIp, 12, 60000)) {
        return new Response("Too many submissions. Please wait a minute.", {
          status: 429,
          headers: { "Retry-After": "60", "Cache-Control": "no-store" },
        });
      }
    }

    const originBase = (env && env.MERIDIAN_ORIGIN ? String(env.MERIDIAN_ORIGIN) : DEFAULT_ORIGIN).replace(/\/+$/, "");
    const originPath = cleanPath === "/sitemap-v2.xml" ? "/sitemap.xml" : cleanPath;
    const originUrl = new URL(originPath + edgeUrl.search, originBase);

    const ttl = method === "GET" || method === "HEAD" ? cacheTtlForPath(cleanPath) : 0;
    const isCacheable = ttl > 0 && !request.headers.has("Authorization");

    // Edge Cache with True SWR (Session cookie is stamped AFTER cache read, never stored in shared cache!)
    const cache = caches.default;
    const cacheKey = isCacheable ? new Request(edgeUrl.origin + cleanPath + edgeUrl.search, { method: "GET" }) : null;
    if (isCacheable && cacheKey) {
      const cached = await cache.match(cacheKey);
      if (cached) {
        const cachedAt = parseInt(cached.headers.get("X-Meridian-Cached-At") || "0", 10);
        const isStale = ttl < 86400 && cachedAt > 0 && (Date.now() - cachedAt) > ttl * 1000;
        if (isStale) {
          const bgInit = { method: "GET", headers: buildOriginHeaders(request, originUrl.host, edgeUrl), redirect: "manual" };
          ctx.waitUntil(fetchAndStore(originUrl, bgInit, cache, cacheKey, originUrl.host, edgeUrl, ttl).catch(() => {}));
        }
        const hitHeaders = new Headers(cached.headers);
        hitHeaders.set("X-Meridian-Edge-Cache", isStale ? "STALE" : "HIT");
        if (method === "GET") {
          await maybeAttachSessionCookie(hitHeaders, request, hmacSecret, clientIp, ua, cleanPath);
        }
        return new Response(method === "HEAD" ? null : cached.body, {
          status: cached.status,
          statusText: cached.statusText,
          headers: hitHeaders,
        });
      }
    }

    const originMethod = isCacheable && method === "HEAD" ? "GET" : method;
    const init = {
      method: originMethod,
      headers: buildOriginHeaders(request, originUrl.host, edgeUrl),
      redirect: "manual",
    };
    if (originMethod !== "GET" && originMethod !== "HEAD") {
      init.body = request.body;
    }

    let originResp;
    try {
      originResp = await fetch(originUrl.toString(), init);
    } catch (err) {
      console.error(JSON.stringify({ event: "origin_fetch_error", path: cleanPath, error: String(err) }));
      return new Response(
        JSON.stringify({ status: "error", detail: "Meridian origin is waking up or temporarily unreachable. Please retry in a few seconds." }),
        { status: 502, headers: { "Content-Type": "application/json; charset=utf-8", "Retry-After": "5", "X-Meridian-Edge-Cache": "ERROR" } }
      );
    }

    const cacheStatus = isCacheable ? "MISS" : "BYPASS";
    const respHeaders = rewriteResponseHeaders(originResp, originUrl.host, edgeUrl, cacheStatus, ttl);

    if (isCacheable && cacheKey && originResp.status === 200) {
      const cacheableResp = new Response(originResp.body, {
        status: originResp.status,
        statusText: originResp.statusText,
        headers: respHeaders,
      });
      ctx.waitUntil(cache.put(cacheKey, cacheableResp.clone()));
      if (method === "HEAD") {
        return new Response(null, { status: originResp.status, statusText: originResp.statusText, headers: respHeaders });
      }
      const clientHeaders = new Headers(respHeaders);
      await maybeAttachSessionCookie(clientHeaders, request, hmacSecret, clientIp, ua, cleanPath);
      return new Response(cacheableResp.body, {
        status: originResp.status,
        statusText: originResp.statusText,
        headers: clientHeaders,
      });
    }

    if (method === "GET" && originResp.status === 200) {
      await maybeAttachSessionCookie(respHeaders, request, hmacSecret, clientIp, ua, cleanPath);
    }
    return new Response(method === "HEAD" ? null : originResp.body, {
      status: originResp.status,
      statusText: originResp.statusText,
      headers: respHeaders,
    });
  },
};
