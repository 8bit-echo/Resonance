# resonance-telemetry

The Cloudflare Worker that receives Resonance's weekly check-in (see
[Telemetry](../../README.md#telemetry)). It keeps a D1 database of install ids,
their version, and the weeks they checked in, and answers a token-protected
stats endpoint. It is not part of the plugin and DroppedNeedle never runs it.

It is deployed at `https://resonance-telemetry.8bit-echo.dev`, which is
what `TELEMETRY_URL` in `plugin.py` points at.

| File | |
|---|---|
| `src/index.js` | The Worker. |
| `cloudflare.config.ts` | Its name, domain, compatibility date and bindings: the D1 database `DB`, the secret `STATS_TOKEN` and three rate limiters. |
| `migrations/` | The database schema, one numbered SQL file per change. |
| `vite.config.ts` | Builds with Vite and the Cloudflare plugin, which `cf` delegates to. |

## Tools

The [Cloudflare CLI](https://developers.cloudflare.com/cf/) (`cf`), with pnpm.
It is installed as a dev dependency, so everything below runs through
`pnpm exec` and needs no global install. (Homebrew's unrelated `cf` formula
shadows a global `cf` on the `PATH`; `pnpm exec cf` avoids it.)

```bash
cd workers/telemetry
pnpm install
pnpm exec cf auth login     # once; cf keeps its own credentials
```

## Changing it

```bash
pnpm dev                    # a local Worker with a local D1, on http://localhost:5173
pnpm run deploy             # build, upload and switch all traffic to it
```

`pnpm run deploy --dry-run` builds and validates without uploading.

Before `pnpm dev` works locally, give the local database the schema:

```bash
pnpm exec cf d1 migrations apply e1a8012e-f699-43e1-9fb5-488635665341 --local
```

A schema change is a new file, never an edit to one already applied:

```bash
pnpm exec cf d1 migrations create add_something                        # writes the next numbered file in migrations/
pnpm exec cf d1 migrations apply e1a8012e-f699-43e1-9fb5-488635665341  # the live database
```

## The stats token

`STATS_TOKEN` is a Worker secret: declared in `cloudflare.config.ts`, its value
set only on Cloudflare. To set or replace it, and keep a copy in the macOS
keychain, since it cannot be read back:

```bash
STATS_TOKEN=$(openssl rand -hex 32)
echo "$STATS_TOKEN" | pnpm exec cf workers secrets update STATS_TOKEN --worker resonance-telemetry --type secret_text
security add-generic-password -U -a "$USER" -s resonance-stats -w "$STATS_TOKEN"
```

## Reading the numbers

```bash
STATS_TOKEN=$(security find-generic-password -s resonance-stats -w)
curl -s -H "Authorization: Bearer $STATS_TOKEN" \
  https://resonance-telemetry.8bit-echo.dev/v1/stats | jq
```

```json
{
  "installs": { "total": 4, "active_8d": 3, "active_30d": 3 },
  "versions_30d": [{ "version": "3.1.0", "installs": 3 }],
  "weekly": [{ "week": "2026-12-14", "installs": 3 }]
}
```

- `active_8d` is the number to watch: every running install checks in at least
  weekly, so it counts the installs still running.
- `weekly` is distinct installs per week (by its Monday, UTC), newest first, for
  the last 26 weeks.
- Your own install is in every count. Its id is `telemetry.install` in the
  plugin's state.
- Anyone can post a check-in, so the counts are honest-effort, not proof.

## Rate limits

The endpoints are public, so the Worker limits them aggressively, keyed by the
caller's IP address, which is never stored:

| Limiter | Limit | Why |
|---|---|---|
| `PING_PER_IP` | 1 check-in per IP per minute | A real install checks in once a week. One that is refused retries on its next hourly run. |
| `PING_GLOBAL` | 20 check-ins a minute, from everyone, across all Cloudflare locations | Caps database writes at about 58,000 rows a day, under D1's free 100,000, however many addresses a flood comes from. |
| `STATS_PER_IP` | 5 stats reads per IP per minute | Nobody needs more. |

A limited request gets `429` with `Retry-After: 60`. The per-IP limits are
counted separately in each Cloudflare location, so they are approximate. Every
request still runs the Worker, so a flood can use up the Workers free plan's
100,000 requests a day; a rate-limiting rule on the `8bit-echo.dev` zone would
stop one before it reaches the Worker.

## Starting over on another account

1. `pnpm exec cf d1 create --name resonance-telemetry`, and put the new
   database's id in `cloudflare.config.ts` and the commands above.
2. `pnpm exec cf d1 migrations apply <database id>`.
3. `pnpm run deploy`, then set the stats token as above.
4. Point `TELEMETRY_URL` in `plugin.py` at the new Worker's URL plus `/v1/ping`.

## API

| Route | |
|---|---|
| `POST /v1/ping` | Body `{"install": <32 lowercase hex>, "version": <≤32 chars>, "api_version": <int>}`, nothing else read. `204`, `400`/`413` for anything malformed, `429` when rate-limited. |
| `GET /v1/stats` | `Authorization: Bearer <STATS_TOKEN>`. The counts above; `429` when rate-limited. |
