# MCP connector (P3-11)

Our research inside Claude and ChatGPT: users connect the app as a remote MCP server and ask about covered
companies; the assistant reads the latest report's rating, target, intrinsic value, valuation, risks, filing
alerts and sources. v1 is read-only (no runs are started). Owner approval 2026-12-03.

Code: `app/backend/routes/mcp.py` (HTTP), `app/backend/services/mcp_server.py` (protocol + tools),
`app/backend/services/mcp_tokens.py` (tokens, metering, rate limit), `app/frontend/src/components/McpConnectorCard.tsx`
(Settings card, mounted in the Menu page under "Connections"). Tests: `tests/test_mcp_connector.py`.

## Endpoint

`POST {API_BASE}/mcp` — MCP Streamable HTTP transport, JSON responses only.

* No SDK: the official `mcp` package is not installed and a lock change forces a full production dependency
  reinstall, so the JSON-RPC subset is hand-written.
* Supported protocol versions: `2025-11-25` (latest), `2025-06-18`, `2025-03-26`, `2024-11-05`. `initialize`
  echoes the client's version when supported, else answers with the latest; a request carrying an unsupported
  `MCP-Protocol-Version` header gets 400.
* Methods: `initialize`, `notifications/initialized` (and any other notification: 202, no body), `ping`,
  `tools/list`, `tools/call`; `resources/list`, `resources/templates/list`, `prompts/list` return empty lists.
  JSON-RPC batches (2025-03-26 clients) up to 20 messages.
* Stateless: no `Mcp-Session-Id`, no server-initiated SSE stream. `GET /mcp` and `DELETE /mcp` return 405.
* CORS: open (`Access-Control-Allow-Origin: *`, no credentials) on `/mcp` only, for browser clients such as the
  MCP Inspector; the app's origin allowlist is unchanged elsewhere (`McpCorsMiddleware`).
* `/mcp` is on the auth gate's public list because it authenticates itself with a personal access token (a session
  JWT is never accepted there).

## Auth: personal access tokens

Signed-in users create tokens in the app (Menu > Connections > Connect to Claude / ChatGPT):

| Route | Auth | Body / result |
|---|---|---|
| `GET /account/mcp-tokens` | JWT | `{tokens: [{id, name, prefix, created_at, last_used_at, revoked_at, active}], usage, max_active, rate_limit_per_min}` |
| `POST /account/mcp-tokens` | JWT | `{name?}` → `{token, token_info, note}` — the token is returned **once** |
| `DELETE /account/mcp-tokens/{id}` | JWT | revoke (404 when not the caller's or already revoked) |

* Format `ahfmcp_` + 43 url-safe chars (256 bits). Only the SHA-256 is stored (`mcp_tokens.token_hash`, unique);
  the display prefix keeps 4 characters after `ahfmcp_`. Verification: shape check, indexed hash lookup, constant-time
  compare. Tokens are never logged. At most 10 active tokens per user.
* MCP requests send `Authorization: Bearer ahfmcp_...`. A missing, malformed, revoked or unknown token, or an
  inactive / deleted account, gets HTTP 401 with `WWW-Authenticate: Bearer realm="mcp", error="invalid_token"`.
* Tables (created lazily with `CREATE TABLE IF NOT EXISTS`; no ALTER of an existing table):
  * `mcp_tokens (id, user_id, name, token_hash UNIQUE, prefix, created_at, last_used_at, revoked_at)`
  * `mcp_usage (user_id, period 'YYYY-MM', calls, updated_at, PRIMARY KEY (user_id, period))`
  Both are erased by self-service account deletion (`account_deletion.RAW_TABLES`).

## Metering and limits

* Every `tools/call` counts one call for the token's user in `mcp_usage` (UTC calendar month). `initialize`,
  `tools/list` and `ping` are free.
* Allowance: `billing.PLANS[plan]["mcp_calls_monthly"]` — Free 300, Starter and Professional unlimited
  (`billing.mcp_call_limit`). Enforced only when `BILLING_ENFORCED` is on; admins are exempt. Over the limit, the
  tool returns `isError: true` with a message the assistant can relay.
* Rate limit: `MCP_RATE_LIMIT_PER_MIN` (default 60) requests per token per minute, fixed window. Redis when
  `REDIS_URL` is set (shared across replicas), else in-process; a Redis error falls back to in-process. Over the limit:
  HTTP 429 with `Retry-After`.

## Tools

All tools are read-only (`annotations.readOnlyHint: true`). Results come back as `structuredContent` and as the same
JSON in a `text` content block. Numbers are rounded and lists capped; prose is never cut mid-word (the thesis and
scenario text are returned whole; other prose that needs a limit ends at a sentence or word boundary with an ellipsis). Every result carries the
"Not investment advice" disclaimer; the server `instructions` say so too.

Access rule (same as `analysis_service.get_run_result`): a user reads their own reports and system reports
(`web_runs.user_id IS NULL`), never another user's. Checkpoint rows and legacy DD rows are excluded. An owner review
hold (`review_holds`) withholds rating, target, intrinsic value and the valuation detail.

| Tool | Input | Returns |
|---|---|---|
| `search_coverage` | `query?` (ticker, name or sector), `limit?` 1-50 | latest readable report per ticker: ticker, name, report date, rating, 12-month target, price at report, currency, sector, report URL, `published` / `own` |
| `get_report` | `ticker` | rating, under-review flag, target, intrinsic value, price at report, upside, 12-month TSR, rating basis, `rating_logic` (below), headline, full thesis, `thesis_claims` and `consistency_notes` (below), `catalysts` (this run's recap), `what_would_change_the_view`, profile, anchor method, valuation methods with weights (and `plausibility_flag`), bull/base/bear (IV, target, probability, full assumptions), consensus target, key risks, data limitations, coverage note, material filings since the report (`filings_since_report`) and material news events since it (`news_events_since_report`), numbered `sources` with `figure_sources`, report URL |
| `get_valuation` | `ticker` | legs (method, weight, value, metric, multiple and its derivation: peer multiple, source, premiums; `plausibility_flag`, `multiple_band_flag`, sources), cross-check methods (same flags), scenarios, DCF (growth path, start margin, WACC, terminal growth and formula, TV share, PV split, net debt, shares, projection rows with fiscal year, `flow_fraction` (the stub share of a year still to count), per-year WACC, discount factor and PV; `timing`; `terminal` inputs: terminal WACC, RONIC = terminal WACC + moat spread, reinvestment = g / RONIC, NOPAT ratio; `equity_bridge`: EV, net debt, minority, preferred, equity-accounted stakes, equity value, shares, value per share), WACC build, SOTP rows, target method and capture, consensus |
| `get_filing_alerts` | `ticker?`, `days?` 1-180 (default 30) | material filings from `filing_events`: date, source, form, title, severity, direction, why, URL — for one ticker, or the caller's watchlist + holdings + readable-report tickers; plus `news_events` / `news_count` (2026-12-05): material press-reported events from `news_events`, each `kind: "news"`, `label: "Material event (news)"`, with date, headline, severity, direction, why and source links (`alerts` keeps its filings-only shape) |

| `get_model` | `ticker` | the three-statement model (below) |

Sources (owner, 2026-12-07): the P0-2 per-ticker registry `data.sources[ticker]` that `get_run_result` attaches on read
(`src/utils/source_registry.py`): every item with `n` (the same numbering as the web report and PDF), title,
publisher, type, date, URL, verified and tier; `source_types` maps type codes to labels. Runs without a registry fall
back to `data.citation_registry` (URL-bearing entries, de-duplicated). Per figure: a value read from a sourced input
carries `sources: [n]` from the registry `fields` map (`consensus_pt`, `guidance`, `street_consensus`, `financials`,
`filed.*`, `sotp`, `filing_watch`); a value our model produced carries `source: "model estimate"` with
`input_sources: [n]` for what it was built from. Nothing is ever left blank or invented. `figure_sources` covers the
headline figures; legs, cross-checks, scenarios and filings carry theirs inline.

### rating_logic (get_report, owner 2026-12-07)

Read from the stored research view (`src/decisions/ratings.build_research_view`), never re-derived:
`published_rating`, `tsr_rating` (= the engine's tactical rating: 12-month TSR against the benchmark),
`structural_rating`, `cap_applied` (published differs from the TSR rating), `cap_reason` (the compliance note that
capped it: valuation unreconciled, value-trap gate, stale research), `neutral_band` {low, high, basis, target,
target_position} at the report price (`price x (1 + expected return +/- 5pp - dividend yield)`), benchmark expected
return, excess return in bps, compliance status and notes. A stored `key_risks` band sentence that contradicts the
published rating or target (prod B58.SI / MSFT / MRVL: capped Neutral, "stays Neutral while the target sits between
X and Y" with the target outside it) is replaced once by a sentence naming the cap and the band (`key_risks_note`).
Unrated, withheld and under-review reports show the label and a note only.

### Thesis checks (get_report, owner 2026-12-07)

- `thesis` and scenario `assumptions` are returned whole.
- Unrated, withheld and under-review reports: currency amounts (currency symbol or ISO code next to a number) and
  multiples (a number followed by `x`, `×` or `times`) are redacted by formula from the thesis, headline, scenario text,
  risks and catalysts; `values_redacted_note` says how many.
- `thesis_claims`: every per-share currency figure and every valuation percentage in the thesis, matched within its
  written rounding to the published value it quotes (`matched_field`, with that value's sources) or marked
  `unsupported`. Aggregates (`$8bn`) and business statistics are not checked.
- `consistency_notes`: figures that match no published value, leg, leg input or scenario; figures labelled as one
  thing that match another ("DCF" that is a scenario value, WACC called growth, DDM called DCF); a benchmark direction
  ("trails") the rating view contradicts. Deterministic, no LLM; the text is not rewritten.

### Plausibility flags (get_report, get_valuation; owner 2026-12-07)

A leg or cross-check worth more than 5x, or less than 1/5, of the report price carries
`plausibility_flag {ratio_to_price, reason, bound}` (`LEG_PLAUSIBILITY_SPOT_RATIO` in `mcp_server.py`; the owner
constants file has no per-share-vs-price bound). Where `valuation_constants.json` `multiple_bands` covers the
market, profile and field (P/E, EV/EBITDA), a multiple outside the owner band carries `multiple_band_flag` citing it.
Flags only: values are as published. Unrated names list one method set in both tools: the profile's intended methods
with weights, `computed: false` where no value was produced.

### get_model (owner 2026-12-07)

Read through `get_run_result`, so the shapes are those after the on-read statement refresh
(`three_statement.refresh_payload_on_read`) with any saved estimate override applied. Returns:

- `currency`: `statement_currency` (an HK name reports in CNY), `price_currency`, `valuation_currency`,
  `statement_to_valuation_fx`. Amounts in millions of the statement currency; expense and outflow lines positive.
- `base`: `columns` (filed history years from `raw_financials`, then FY+1E..FY+5E), `lines`: revenue, gross_profit,
  rnd, sga, opex, ebitda, da, ebit, interest_expense, interest_income, tax, net_income, capex, delta_nwc,
  fcf_cfo_less_capex, fcff (forecast UFCF from the guidance forecast rows, converted back at the stored rate), cash,
  debt, equity, shares, eps. Banks and insurers return their own rows (NII, fees, provisions, CET1, BVPS ...).
- `scenarios`: bull / bear statements when `three_statements_scenarios` is stored, each with its tie-out.
- `tie_out`: the assertion suite, results grouped per assertion (checked, passed, max |diff|), failures. A model that
  failed its tie-out is withheld by the engine; the tool then returns `model_withheld` and the failures.
- `statement_assumptions`: each line's value, source, `vintage` (filed years to FY0, guidance as-of date, price date,
  report date) and what it feeds.
- `guidance_forecast`: archetype and reason, horizon and fade years, per-year path (`fiscal_year`, growth, EBIT and FCF
  margin, `basis`: guidance / street consensus / engine path / archetype fade / steady state, `why_steps`, sources),
  the steps text, invariants, flags and terminal inputs.
- Unrated, withheld and under-review reports: withheld with a note.

Deep links: `{APP_BASE_URL}/#/report/<run_id>` (relative `#/report/<run_id>` when `APP_BASE_URL` is unset).

## Example

```http
POST /mcp
Authorization: Bearer ahfmcp_...
Content-Type: application/json
Accept: application/json, text/event-stream

{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"demo","version":"1"}}}
```

```json
{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-06-18","capabilities":{"tools":{"listChanged":false}},
 "serverInfo":{"name":"equitable-research","title":"Equitable Research","version":"1.0.0"},
 "instructions":"Equity research from AI Hedge Fund: ... Not investment advice. ..."}}
```

```json
{"jsonrpc":"2.0","method":"notifications/initialized"}
```
→ `202 Accepted`, empty body.

```json
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"get_report","arguments":{"ticker":"AAPL"}}}
```

```json
{"jsonrpc":"2.0","id":2,"result":{"isError":false,
 "structuredContent":{"ticker":"AAPL","name":"Apple Inc.","report_date":"2026-11-28","rating":"Neutral",
   "target_12m":250.1,"intrinsic_value":231.4,"price_at_report":238.0,"upside_to_target_pct":5.1,
   "valuation_methods":[{"method":"Forward P/E","weight":0.5,"value":240.2}, "..."],
   "report_url":"https://<app>/#/report/<run_id>","sources":[{"id":1,"title":"Q4 release","url":"https://..."}],
   "disclaimer":"Not investment advice. ..."},
 "content":[{"type":"text","text":"{\"ticker\":\"AAPL\", ...}"}]}}
```

curl smoke test:

```bash
curl -s "$API/mcp" -H "Authorization: Bearer $MCP_TOKEN" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

## Auth: OAuth 2.1 (Claude and ChatGPT connectors, owner 2026-12-04)

Claude's custom connectors and ChatGPT's connectors sign the user in; they cannot take a pasted header. Code:
`app/backend/services/mcp_oauth.py`, `app/backend/routes/mcp_oauth.py`, consent page
`app/frontend/src/pages/ConnectAuthorizePage.tsx` (`#/connect/authorize`). Tests: `tests/test_mcp_oauth.py`.

| Endpoint | Purpose |
|---|---|
| `GET /.well-known/oauth-protected-resource[/mcp]` | RFC 9728: resource `{base}/mcp`, authorization server `{base}` |
| `GET /.well-known/oauth-authorization-server`, `/.well-known/openid-configuration` | RFC 8414 metadata |
| `POST /oauth/register` | RFC 7591 dynamic registration (https redirect URIs, or http on loopback) |
| `GET /oauth/authorize` | validates, stores the request 10 min, redirects to `{APP_BASE_URL}/#/connect/authorize?request=<id>` |
| `GET /oauth/requests/{id}`, `POST .../decision` | (session JWT) consent screen data; Allow/Decline -> the client's redirect URL |
| `POST /oauth/token` | `authorization_code` (PKCE S256 required) and `refresh_token` |
| `POST /oauth/revoke` | RFC 7009; revoking either token ends the connection |
| `GET /account/mcp-connections`, `DELETE .../{id}` | (session JWT) connected apps, Disconnect |

* Clients register by DCR or by a **Client ID Metadata Document** (an https `client_id` whose JSON lists the
  redirect URIs; public clients only). The fetch is guarded: https only, every resolved address must be public,
  no redirects, 16 KB cap, 5 s timeout; cached 24 h.
* `redirect_uri` must match a registered one exactly. An unknown client or unregistered redirect is shown as an error
  page and never redirected to. Other errors go back to the client's redirect URI with `state` and `iss`.
* `resource` (RFC 8707), when sent, must be this server's `/mcp`.
* Tokens are opaque: `ahfoat_` access (1 hour), `ahfort_` refresh (30 days, rotated on every use). Presenting a
  rotated refresh token again revokes the whole connection (replay detection). Only SHA-256 hashes are stored.
* `/mcp` accepts either credential; an OAuth connection is rate-limited per grant like a token. The 401 carries
  `WWW-Authenticate: Bearer resource_metadata="{base}/.well-known/oauth-protected-resource/mcp"`.
* Unauthenticated endpoints are per-IP limited (register 20, authorize 60, token 60 a minute).
* Tables (lazy, no ALTER): `oauth_clients`, `oauth_requests`, `oauth_codes`, `oauth_grants`, `oauth_tokens`;
  grants, tokens and codes are erased by account deletion.
* **Env:** `APP_BASE_URL` (the web app origin; authorize fails closed with 503 when unset) and optionally
  `MCP_PUBLIC_URL` (this API's public origin; else taken from `X-Forwarded-Proto` / `Host`).

## Connecting an assistant

* **Claude app / claude.ai** (Settings > Connectors > Add custom connector): paste the server URL, Connect, sign in
  and choose Allow.
* **ChatGPT** (Settings > Apps & Connectors > Advanced settings > Developer mode): create a connector with the
  server URL and OAuth; sign in and choose Allow.
* **Claude Code**: `claude mcp add --transport http equitable https://mcp.equitableresearch.app/mcp` (OAuth via `/mcp` in Claude
  Code), or with a personal access token: `--header "Authorization: Bearer <token>"`.

## Follow-ups

1. Directory listings (Claude connector directory, ChatGPT apps): submission and review are the owner's.
2. **Write tools**: start an analysis (`run_analysis`, metered by credits through `billing.reserve_run`), add to
   watchlist, ask a market question. Need confirmation semantics (`destructiveHint`) and per-tool scopes on tokens.
3. Token scopes and expiry; per-token usage breakdown in Settings.
4. Optional SSE streaming for long tools (only needed once write tools start runs).
5. Use the covered-universe endpoint (`/analysis/covered`) for `search_coverage` once it lands, instead of querying
   `web_runs` directly.
