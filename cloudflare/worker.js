/**
 * Meridian — Cloudflare Edge Reverse Proxy & Smart Cache Worker
 * Proxies public traffic to Hugging Face Space origin with streaming bodies,
 * edge caching for static assets & public GET routes, and strict cache bypass
 * for POST mutations, AI Q&A, health checks, and Gradio console routes.
 */

const DEFAULT_ORIGIN = "https://ravi486chauhan-extrovertnerd-geo.hf.space";

function cacheTtlForPath(pathname) {
  if (pathname.startsWith("/static/") || pathname.startsWith("/og/")) {
    return 604800; // 7 days for immutable static assets & OG PNG cards
  }
  if (pathname === "/compare" || pathname.startsWith("/compare/")) {
    return 600; // 10 min for heavy multi-API bilateral comparison pages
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
    return 120; // 2m edge cache for live homepage
  }
  return 300; // 5m edge cache for /brief/*, /daily, /map, /country/*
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
  // Remove hop-by-hop headers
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
    } catch (_) {
      // Keep relative Location headers intact
    }
  }
  headers.set("X-Meridian-Edge-Cache", cacheStatus);
  // Strip HF Space canonical header so search engines index the edge/custom domain cleanly
  headers.delete("Link");
  if (ttl > 0 && origResp.status === 200) {
    headers.delete("Set-Cookie");
    headers.set("Vary", "Accept-Encoding");
    headers.set(
      "Cache-Control",
      ttl >= 86400
        ? `public, max-age=${ttl}, immutable`
        : `public, max-age=${ttl}, s-maxage=${ttl}, stale-while-revalidate=${ttl * 6}`
    );
  } else {
    headers.set("Cache-Control", "no-store");
  }
  return headers;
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

    // 1. Check Cloudflare Edge Cache for cacheable GET/HEAD requests
    const cache = caches.default;
    const cacheKey = isCacheable ? new Request(edgeUrl.toString(), { method: "GET" }) : null;
    if (isCacheable && cacheKey) {
      const cached = await cache.match(cacheKey);
      if (cached) {
        const hitHeaders = new Headers(cached.headers);
        hitHeaders.set("X-Meridian-Edge-Cache", "HIT");
        return new Response(method === "HEAD" ? null : cached.body, {
          status: cached.status,
          statusText: cached.statusText,
          headers: hitHeaders,
        });
      }
    }

    // 2. Stream request directly to Hugging Face Space origin (no full-body buffering)
    // Normalize cacheable HEAD -> GET to origin so FastAPI @app.get routes populate the edge cache cleanly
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
      console.error(JSON.stringify({ event: "origin_fetch_error", path: edgeUrl.pathname, error: String(err) }));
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

    const outResp = new Response(method === "HEAD" ? null : originResp.body, {
      status: originResp.status,
      statusText: originResp.statusText,
      headers: respHeaders,
    });

    // 3. Populate Cloudflare Edge Cache asynchronously without delaying response stream
    if (isCacheable && cacheKey && method === "GET" && originResp.status === 200) {
      ctx.waitUntil(cache.put(cacheKey, outResp.clone()));
    }

    return outResp;
  },
};
