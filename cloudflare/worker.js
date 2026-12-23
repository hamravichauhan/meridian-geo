/**
 * Meridian — Cloudflare Edge Reverse Proxy & True Stale-While-Revalidate (SWR) Cache Worker
 * Serves cached HTML/data instantaneously (~80-110ms) and refreshes stale entries silently
 * in the background via ctx.waitUntil(), eliminating cold Hugging Face Space waits.
 */

const DEFAULT_ORIGIN = "https://ravi486chauhan-extrovertnerd-geo.hf.space";

function cacheTtlForPath(pathname) {
  if (pathname.startsWith("/static/") || pathname.startsWith("/og/")) {
    return 604800; // 7 days for immutable static assets & OG PNG cards
  }
  if (pathname === "/compare" || pathname.startsWith("/compare/")) {
    return 600; // 10 min soft TTL (60 min SWR window) for bilateral comparisons
  }
  if (
    pathname === "/sitemap.xml" ||
    pathname === "/robots.txt" ||
    pathname === "/rss.xml" ||
    pathname === "/daily.xml" ||
    pathname === "/feed.json"
  ) {
    return 300; // 5m for feeds & sitemaps
  }
  if (
    pathname === "/health" ||
    pathname === "/api/v1/health" ||
    pathname.startsWith("/gradio") ||
    pathname.startsWith("/api/v1/watcher")
  ) {
    return 0; // Never cache health, admin, or dynamic watcher API
  }
  if (pathname.startsWith("/api/v1/charts/")) {
    return 1800; // 30m for chart CSV/JSON exports
  }
  if (pathname === "/") {
    return 120; // 2m soft TTL (12m SWR window) for live homepage
  }
  return 300; // 5m soft TTL (30m SWR window) for /brief/*, /daily, /map, /country/*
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
  headers.set("X-Meridian-Edge-Cache", cacheStatus);
  headers.delete("Link");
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
    const edgeUrl = new URL(request.url);
    const cleanPath = edgeUrl.pathname.replace(/^\/+/, "/");
    if (cleanPath === "/googlef2c100309c10b322.html") {
      return new Response("google-site-verification: googlef2c100309c10b322.html", {
        status: 200,
        headers: {
          "Content-Type": "text/html; charset=utf-8",
          "Cache-Control": "public, max-age=86400",
        },
      });
    }
    const originBase = (env && env.MERIDIAN_ORIGIN ? String(env.MERIDIAN_ORIGIN) : DEFAULT_ORIGIN).replace(/\/+$/, "");
    const originUrl = new URL(cleanPath + edgeUrl.search, originBase);

    const method = request.method.toUpperCase();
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
          const bgInit = {
            method: "GET",
            headers: buildOriginHeaders(request, originUrl.host, edgeUrl),
            redirect: "manual",
          };
          ctx.waitUntil(
            fetchAndStore(originUrl, bgInit, cache, cacheKey, originUrl.host, edgeUrl, ttl).catch(() => {})
          );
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

    // 2. Origin fetch (normalize cacheable HEAD -> GET to populate edge cache)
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
        {
          status: 502,
          headers: {
            "Content-Type": "application/json; charset=utf-8",
            "Retry-After": "5",
            "X-Meridian-Edge-Cache": "ERROR",
          },
        }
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
