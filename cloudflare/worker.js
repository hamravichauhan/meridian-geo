/**
 * Meridian — Cloudflare Edge WAF, Anti-Scraping Shield & True SWR Cache Worker
 * Defense-in-depth at the edge:
 *   1. Strict HTTP method allowlist (GET/HEAD/POST/OPTIONS), 64KB POST cap, 512B query cap
 *   2. WAF payload inspection (SQLi, XSS, LFI, JNDI/Log4Shell, scanner probes)
 *   3. Internal /gradio lockdown on public domain (404)
 *   4. AI crawler & headless/script scraper firewall (preserving Googlebot & social previews)
 *   5. Same-origin API anti-harvesting guard + dual per-IP burst limits (60/min read, 12/min POST)
 *   6. Origin fingerprint stripping + HSTS + Permissions-Policy + True SWR Edge Caching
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

function checkEdgeRateLimit(bucketKey, maxPerMin) {
  if (!bucketKey) return true;
  const now = Date.now();
  const cutoff = now - 60000;
  let arr = IP_WINDOWS.get(bucketKey);
  if (!arr) {
    if (IP_WINDOWS.size > 6000) IP_WINDOWS.clear();
    arr = [];
    IP_WINDOWS.set(bucketKey, arr);
  }
  while (arr.length && arr[0] < cutoff) arr.shift();
  if (arr.length >= maxPerMin) return false;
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

function isVulnerabilityProbe(pathname) {
  const p = pathname.toLowerCase();
  return PROBE_PARTS.some((part) => p.includes(part));
}

function isWafAttack(pathname, search) {
  const blob = (pathname + search).toLowerCase();
  return WAF_ATTACK_PATTERNS.some((pat) => blob.includes(pat));
}

function cacheTtlForPath(pathname) {
  if (pathname.startsWith("/static/") || pathname.startsWith("/og/")) return 604800;
  if (pathname === "/compare" || pathname.startsWith("/compare/")) return 600;
  if (
    pathname === "/sitemap.xml" ||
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

    if (edgeUrl.search.length > MAX_QUERY_LEN) {
      return new Response("Query string too long", { status: 414, headers: { "Cache-Control": "no-store" } });
    }

    // 0A. Lockdown internal Gradio admin mount & vulnerability probes on public edge
    if (cleanPath === "/gradio" || cleanPath.startsWith("/gradio/") || isVulnerabilityProbe(cleanPath)) {
      return new Response("Not found", { status: 404, headers: { "Cache-Control": "no-store" } });
    }

    // 0B. WAF payload inspection (SQLi, XSS, LFI, Log4Shell)
    if (isWafAttack(cleanPath, edgeUrl.search)) {
      return new Response("Blocked by security policy.", { status: 403, headers: { "Cache-Control": "no-store" } });
    }

    // 0C. POST payload size limit (64KB DoS protection)
    if (method === "POST") {
      const cl = parseInt(request.headers.get("content-length") || "0", 10);
      if (cl > MAX_POST_BYTES) {
        return new Response("Payload too large", { status: 413, headers: { "Cache-Control": "no-store" } });
      }
    }

    // 0D. Google Search Console verification file
    if (cleanPath === "/googlef2c100309c10b322.html") {
      return new Response("google-site-verification: googlef2c100309c10b322.html", {
        status: 200,
        headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "public, max-age=86400" },
      });
    }

    const ua = (request.headers.get("user-agent") || "").trim().toLowerCase();
    const isHealth = cleanPath === "/health" || cleanPath === "/api/v1/health";

    // 0E. Block AI training crawlers, headless browsers, and script scrapers
    if (!isHealth && isBlockedScraper(ua)) {
      return new Response("Automated scraping is not permitted.", {
        status: 403,
        headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
      });
    }

    // 0F. Same-origin anti-harvesting guard on internal JSON APIs
    if (
      cleanPath.startsWith("/api/v1/") &&
      !isHealth &&
      !cleanPath.startsWith("/api/v1/charts/")
    ) {
      const fetchSite = (request.headers.get("sec-fetch-site") || "").toLowerCase();
      const referer = request.headers.get("referer") || "";
      const sameOriginRef = referer.startsWith(edgeUrl.origin + "/") || referer === edgeUrl.origin;
      if (fetchSite !== "same-origin" && !sameOriginRef) {
        return new Response(JSON.stringify({ detail: "Direct API harvesting is not permitted." }), {
          status: 403,
          headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
        });
      }
    }

    // 0G. Dual per-IP edge rate limits (60/min general, 12/min POST mutations)
    const clientIp = request.headers.get("CF-Connecting-IP") || "";
    if (!isHealth && !isAllowedSearchOrSocialBot(ua)) {
      if (!checkEdgeRateLimit("all:" + clientIp, 60)) {
        return new Response("Too many requests. Please slow down.", {
          status: 429,
          headers: { "Retry-After": "60", "Cache-Control": "no-store" },
        });
      }
      if (method === "POST" && !checkEdgeRateLimit("post:" + clientIp, 12)) {
        return new Response("Too many submissions. Please wait a minute.", {
          status: 429,
          headers: { "Retry-After": "60", "Cache-Control": "no-store" },
        });
      }
    }

    const originBase = (env && env.MERIDIAN_ORIGIN ? String(env.MERIDIAN_ORIGIN) : DEFAULT_ORIGIN).replace(/\/+$/, "");
    const originUrl = new URL(cleanPath + edgeUrl.search, originBase);

    const ttl = method === "GET" || method === "HEAD" ? cacheTtlForPath(cleanPath) : 0;
    const isCacheable = ttl > 0 && !request.headers.has("Authorization");

    // 1. Check Cloudflare Edge Cache with True Background SWR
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
        return new Response(method === "HEAD" ? null : cached.body, {
          status: cached.status,
          statusText: cached.statusText,
          headers: hitHeaders,
        });
      }
    }

    // 2. Origin fetch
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
      return cacheableResp;
    }

    return new Response(method === "HEAD" ? null : originResp.body, {
      status: originResp.status,
      statusText: originResp.statusText,
      headers: respHeaders,
    });
  },
};
