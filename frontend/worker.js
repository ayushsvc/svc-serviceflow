function withSecurityHeaders(response) {
  const headers = new Headers(response.headers);
  headers.set("X-Content-Type-Options", "nosniff");
  headers.set("X-Frame-Options", "DENY");
  if (!headers.has("Content-Security-Policy")) {
    headers.set("Content-Security-Policy", "frame-ancestors 'none'");
  }
  headers.set("Strict-Transport-Security", "max-age=31536000; includeSubDomains");
  headers.set("Referrer-Policy", "strict-origin-when-cross-origin");
  headers.set("Permissions-Policy", "camera=(), microphone=(), geolocation=()");
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

export default {
  // Optional scheduled handler (disabled in wrangler.toml by default to preserve serverless DB quota)
  async scheduled(event, env, ctx) {
    ctx.waitUntil(
      fetch("https://svc-serviceflow-backend.onrender.com/health")
        .then((res) => console.log("Render health ping status:", res.status))
        .catch((err) => console.warn("Render health ping failed:", err))
    );
  },

  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname.startsWith("/api/v1/")) {
      try {
        const backendOrigin = "https://svc-serviceflow-backend.onrender.com";
        const upstreamPath = url.pathname === "/api/v1/health" ? "/health" : url.pathname;
        const targetUrl = backendOrigin + upstreamPath + url.search;
        const headers = new Headers(request.headers);
        headers.set("Host", "svc-serviceflow-backend.onrender.com");
        const clientIp = request.headers.get("CF-Connecting-IP") || request.headers.get("x-real-ip");
        if (clientIp) {
          headers.set("CF-Connecting-IP", clientIp);
          headers.set("X-Forwarded-For", clientIp);
        }

        const proxyRequest = new Request(targetUrl, {
          method: request.method,
          headers: headers,
          body: ["GET", "HEAD"].includes(request.method) ? undefined : request.body,
          redirect: "follow",
        });

        return await fetch(proxyRequest);
      } catch (err) {
        return new Response(
          JSON.stringify({
            error: "Backend proxy connection failed",
            detail: err.message,
          }),
          {
            status: 502,
            headers: { "Content-Type": "application/json" },
          }
        );
      }
    }
    if (env.ASSETS) {
      const response = await env.ASSETS.fetch(request);
      if (response.status === 404 && !url.pathname.includes(".")) {
        const fallback = await env.ASSETS.fetch(new Request(new URL("/", request.url), request));
        return withSecurityHeaders(fallback);
      }
      return withSecurityHeaders(response);
    }
    return withSecurityHeaders(new Response("Frontend assets loading...", { status: 200 }));
  },
};
