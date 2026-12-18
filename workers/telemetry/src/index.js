// Counts Resonance installs. Each install POSTs, at most weekly:
//   {"install": "<32 hex>", "version": "3.1.0", "api_version": 2}
// Nothing else is accepted, and nothing about the request (IP address,
// User-Agent, country) is stored. The IP address is used only as a rate-limit key.
//
//   POST /v1/ping   record a check-in; 204, 400 for anything malformed, 429 when limited
//   GET  /v1/stats  counts, for whoever holds STATS_TOKEN (a Worker secret)
//
// Rate limits (cloudflare.config.ts) are aggressive because a real install
// checks in once a week and retries a refused check-in an hour later:
//   PING_PER_IP   1 check-in per IP per minute, before anything else is read
//   PING_GLOBAL   20 check-ins a minute from everyone, before the database
//                 write: about 58,000 rows a day at most, under D1's free 100,000
//   STATS_PER_IP  5 stats reads per IP per minute

const INSTALL = /^[0-9a-f]{32}$/;
const VERSION = /^[0-9A-Za-z.+-]{1,32}$/;
const MAX_BODY = 1024;

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    if (pathname === "/v1/ping" && request.method === "POST") {
      if (!(await allowed(env.PING_PER_IP, clientIp(request)))) return tooMany();
      return ping(request, env);
    }
    if (pathname === "/v1/stats" && request.method === "GET") {
      if (!(await allowed(env.STATS_PER_IP, clientIp(request)))) return tooMany();
      return stats(request, env);
    }
    return new Response("not found", { status: 404 });
  },
};

async function ping(request, env) {
  const text = await request.text();
  if (text.length > MAX_BODY) return new Response("too large", { status: 413 });
  let body;
  try {
    body = JSON.parse(text);
  } catch {
    return new Response("not json", { status: 400 });
  }
  const { install, version, api_version: apiVersion } = body ?? {};
  if (typeof install !== "string" || !INSTALL.test(install)
      || typeof version !== "string" || !VERSION.test(version)
      || !Number.isInteger(apiVersion) || apiVersion < 0 || apiVersion > 1000) {
    return new Response("bad check-in", { status: 400 });
  }
  if (!(await allowed(env.PING_GLOBAL, "all"))) return tooMany();
  const now = new Date().toISOString();
  await env.DB.batch([
    env.DB.prepare(
      `INSERT INTO installs (install, version, api_version, first_seen, last_seen)
       VALUES (?1, ?2, ?3, ?4, ?4)
       ON CONFLICT (install) DO UPDATE SET
         version = excluded.version, api_version = excluded.api_version, last_seen = excluded.last_seen`,
    ).bind(install, version, apiVersion, now),
    env.DB.prepare(
      `INSERT INTO checkins (week, install, version) VALUES (?1, ?2, ?3)
       ON CONFLICT (week, install) DO UPDATE SET version = excluded.version`,
    ).bind(mondayOf(new Date()), install, version),
  ]);
  return new Response(null, { status: 204 });
}

async function stats(request, env) {
  if (!env.STATS_TOKEN || !(await sameSecret(request.headers.get("Authorization") ?? "", `Bearer ${env.STATS_TOKEN}`))) {
    return new Response("unauthorized", { status: 401 });
  }
  const since = (days) => new Date(Date.now() - days * 86_400_000).toISOString();
  const [active, versions, weeks] = await env.DB.batch([
    env.DB.prepare(
      `SELECT COUNT(*) AS total,
              SUM(last_seen >= ?1) AS active_8d,
              SUM(last_seen >= ?2) AS active_30d
         FROM installs`,
    ).bind(since(8), since(30)),
    env.DB.prepare(
      `SELECT version, COUNT(*) AS installs FROM installs
        WHERE last_seen >= ?1 GROUP BY version ORDER BY installs DESC, version DESC`,
    ).bind(since(30)),
    env.DB.prepare(
      `SELECT week, COUNT(*) AS installs FROM checkins
        GROUP BY week ORDER BY week DESC LIMIT 26`,
    ),
  ]);
  const row = active.results[0] ?? {};
  return Response.json({
    // A check-in comes at most weekly, so 8 days catches every install still running.
    installs: { total: row.total ?? 0, active_8d: row.active_8d ?? 0, active_30d: row.active_30d ?? 0 },
    versions_30d: versions.results,
    weekly: weeks.results,
  });
}

async function allowed(limiter, key) {
  const { success } = await limiter.limit({ key });
  return success;
}

// Set by Cloudflare on every request; absent only outside it (tests, local dev).
function clientIp(request) {
  return request.headers.get("CF-Connecting-IP") ?? "unknown";
}

function tooMany() {
  return new Response("too many requests", { status: 429, headers: { "Retry-After": "60" } });
}

// The Monday (UTC) starting the week `date` falls in, as YYYY-MM-DD.
function mondayOf(date) {
  const day = new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate()));
  day.setUTCDate(day.getUTCDate() - ((day.getUTCDay() + 6) % 7));
  return day.toISOString().slice(0, 10);
}

// Compares two strings without leaking, through timing, how much of a guess was right.
async function sameSecret(given, expected) {
  const encoder = new TextEncoder();
  const [a, b] = await Promise.all([given, expected].map((s) => crypto.subtle.digest("SHA-256", encoder.encode(s))));
  return crypto.subtle.timingSafeEqual(a, b);
}
