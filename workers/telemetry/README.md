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
| `cloudflare.config.ts` | Its name, domain, compatibility date and bindings: the D1 database `DB`, the secret `STATS_TOKEN`, two rate limiters, and the `CheckinBudget` Durable Object. |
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

The endpoints are public, so the Worker limits them aggressively. The per-IP
limits use the caller's IP address as the key; it is never stored.

| Limit | What | How |
|---|---|---|
| 1 check-in per IP per minute | `PING_PER_IP` | Cloudflare rate-limit binding, before the body is read |
| 5 stats reads per IP per minute | `STATS_PER_IP` | Cloudflare rate-limit binding |
| 20 check-ins a minute, and 5,000 a day (UTC), from installs not seen before | `CheckinBudget` | A Durable Object, asked just before the database write |
| 1 database write per known install every 6 days | `KNOWN_WRITE_INTERVAL_MS` | A known install skips the budget; a check-in inside the 6 days gets `204` and writes nothing |

A refused request gets `429` with `Retry-After: 60`. A real install checks in
once a week and retries a refused check-in on its next hourly run, so none of
these turn away real use.

- **The per-IP limits are approximate.** Cloudflare counts them separately in
  each location and updates the counts in the background, so a burst gets well
  past them (in a test, 36 of 40 quick stats reads got through a limit of 5).
  They are a cheap first filter.
- **The budget is exact.** It is one Durable Object, so there is a single count
  for the whole world. A check-in writes about 4 rows counting indexes, so 5,000
  new installs a day is at most about 20,000 rows, well under D1's free 100,000.
  If the budget can't be reached, a new install's check-in is refused. The
  limits are `BUDGET_PER_MINUTE` and `BUDGET_PER_DAY` in `src/index.js`.
- **Installs already in the database skip the budget**, so a flood of made-up
  ids can use up the day's budget but can't stop real installs being counted.
  Install ids are random 128-bit values known only to each install, so a real
  one can't be guessed. To stop an id that is known from being used to flood
  the database, each is written at most once every 6 days, which is still more
  often than the plugin's weekly check-in. The cost is one database read per
  check-in, against D1's free 5,000,000 rows read a day.
- **What a flood can still do:** delay a brand-new install's first check-in
  until the budget resets at midnight UTC. And because a known install is
  written at most every 6 days, an upgrade shows in `versions_30d` at its next
  written check-in, within about a week.
- **Every request still runs the Worker**, so a flood can use up the Workers
  free plan's 100,000 requests a day. A rate-limiting rule on the
  `8bit-echo.dev` zone would stop one before it reaches the Worker.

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
