# Compare search (landing page), 2026-12-04

Branch `feat/landing-compare-search`. Not deployed: nothing is merged to `main`.

## What it does

The landing search box now understands comparisons. Typing several names, "X vs Y", or a peer set opens a
Compare page (`#/compare?q=...`) that lays the latest stored report on each name side by side, with
comparison notes generated from the numbers.

* **Stored reports only.** Every figure comes from a finished report the caller can already open: system reports
  (`web_runs.user_id IS NULL`, the covered universe) and, when signed in, the user's own reports. Other users' reports
  are never read. Signed-out visitors can compare too, over system reports only (see "Who may compare").
  Runs on the History hide list (`history_hidden_runs`) are skipped.
  A comparison starts **no analysis** and spends **no credit**. A test pins that `queue_client.enqueue_analysis` is
  never called.
* **Names with no report** are listed separately as "No report yet on MOH, UNH". Each has a "Run an analysis of MOH"
  button: the normal paid run, using the same `runTicker` navigation as the covered-report bar. Nothing runs on its own.
  For a signed-out visitor the button opens sign-in and returns to the comparison afterwards.
* **No display-only valuation.** The page shows each report's own rating, target, intrinsic value, scenario targets,
  weighted legs (each at its own value from the method table, never a leg with zero weight) and assumptions. The only
  arithmetic is:
  * upside (the same target ÷ price − 1 the coverage list uses, and only when the report did not store it);
  * our target against consensus, shown only when both are in the same currency;
  * a "≈ US$" line that converts the same stored figure at today's exchange rate so listings in different currencies
    can be read together. It is never used to rank anything.
* **Optional AI summary, off by default.** It is **off unless `COMPARE_NARRATIVE=on`** (also `1`, `true`, `yes`) is
  set on the server (owner, 2026-12-04). The compare response carries `narrative_enabled`, and the page shows the
  "Summarise with AI" button only when it is true and the user is signed in. When enabled, a click makes one
  `deepseek-v4-flash` call over a facts block built from the rows, metered as `run_type=compare_narrative`. A
  numeric-leak guard withholds the summary if it contains any figure (two or more digits) that is not in the facts
  block. The page works fully without it.

## Query grammar

The server reads the query authoritatively (`report_compare.parse_query`). The frontend (`lib/compareQuery.ts`) only
decides, as the user types, whether Enter goes to Compare rather than to a company search, a market question or a new
run. When in doubt it does not take over the input.

| Input | Read as |
|---|---|
| `NVDA vs AMD vs AVGO`, `nvda versus amd`, `NVDA v AMD` | explicit list |
| `compare MOH UNH CVS`, `comp NVDA AMD`, `对比 NVDA, AMD`, `比较 …` | explicit list (prefix stripped) |
| `NVDA, AMD & AVGO`, `NVDA + AMD`, `NVDA / AMD`, `NVDA and AMD`, `、` `，` | explicit list |
| `MOH UNH CVS` (space-separated) | list, when every token is ticker-shaped (capitals as typed, a digit, or a ticker we hold) |
| `9988 vs d05` | `09988.HK`, `D05.SI` (canonical tickers, any spelling) |
| `Broadcom vs NVIDIA` | resolved by covered-universe / report name (exact or unique prefix) |
| `China internet`, `Singapore banks`, `US semis`, `香港 银行` | peer set: market words and/or sector words |
| `peers of NVDA`, `NVDA peers`, `competitors of NVDA`, `NVDA 同业` | peers of a name: same profile (static ticker map), else same broad sector |

* Markets: US, HK, SG, CN (the China *region*, see "China exposure" below), JP, KR. HK means any Hong Kong listing.
  A US filter excludes US listings that are on the China list (China ADRs).
* Sectors: banks, insurers, internet, semiconductors, software, healthcare, REITs, telecom, energy, autos, consumer,
  crypto, industrials, financials, tech. They are matched against the report's sector, profile and industry, taken
  from `web_runs.sector` / `profile_name` and the static `TICKER_SECTOR_LOOKUP` / `SGX_TICKER_SECTOR_LOOKUP` (no
  payload is loaded to classify).
* A peer set lists covered names first, then the most recent. It is capped at 8 names (`MAX_TICKERS`), and the
  response says how many more there were.
* Words such as "Apple" or "tesla", typed in lower or mixed case and not resolvable, are reported as
  "Not recognised". They are never offered as a run on the symbol "APPLE".
* On the landing page, comparison takes priority over question mode, because "NVDA vs AMD vs AVGO" has 4+ words.
  A trailing `?` still means a market question. "Bank of America" and "Johnson & Johnson" stay company searches.

### China exposure (owner, 2026-12-04)

"China" / "中国" no longer means "every HK listing". A name is in the China region when it is:

1. a mainland A or B share (`.SS` / `.SZ`, including Shanghai `900xxx` and Shenzhen `200xxx` B shares), or
2. a Hong Kong or US listing named in **`CHINA_EXPOSURE_LISTINGS`** (`app/backend/services/report_compare.py`):
   companies whose operations are mainly in mainland China.

The list (canonical tickers, 5-digit `.HK`, bare US symbols; 137 entries) is grouped as:

* Internet, platforms and media: Alibaba, Tencent, Meituan, JD, Baidu, NetEase, PDD, Trip.com, Kuaishou, Bilibili,
  Tencent Music, KE Holdings, Weibo, SenseTime, GDS, VNET, iQIYI, Autohome, Full Truck Alliance, TAL, New Oriental,
  East Buy, Futu, ZTO, JD Health, Kingdee, China Literature (HK and US lines where both exist).
* Hardware, autos and mobility: Xiaomi, BYD, NIO, XPeng, Li Auto, Pony AI, Geely, Great Wall, GAC, Lenovo, SMIC,
  Hua Hong, Sunny Optical, BYD Electronic, Leapmotor.
* Consumer: Luckin, Mengniu, China Resources Beer, Haidilao, Nongfu Spring, Li Ning, Anta, Yum China, Tsingtao, Feihe,
  Pop Mart, Tingyi, Want Want, Mixue, Haier Smart Home.
* Healthcare: WuXi Biologics, Sino Biopharm, CSPC, Innovent, BeOne (BeiGene), WuXi AppTec, Kanzhun.
* Solar, energy, materials and utilities: JinkoSolar, Xinyi Solar, GCL Tech, PetroChina, Sinopec, CNOOC, Shenhua,
  Huaneng, China Resources Power, ENN, Yankuang, Zijin, Chalco, Longyuan, CMOC.
* Property: China Overseas Land, China Resources Land, Vanke, Longfor, China Resources Mixc, Country Garden
  Services, CIFI.
* Banks, insurers and brokers: CCB, ICBC, Bank of China, ABC, China Merchants Bank, BoCom, CITIC Bank, Minsheng,
  Everbright Bank, Ping An, China Life, CPIC, PICC Group, PICC P&C, CITIC Securities, Haitong, CICC.
* Telecoms, industrials and infrastructure (SOEs): China Mobile, China Unicom, China Telecom, CRRC, CCCC, CREC, CRCC,
  Air China, China Eastern, China Southern, CIMC, COSCO Shipping, China Merchants Port.

**Deliberately absent:** HSBC (`00005.HK`), Standard Chartered (`02888.HK`), AIA (`01299.HK`), HKEX (`00388.HK`),
CK Hutchison (`00001.HK`) and other HK / international names (CLP, Hang Seng Bank, HK landlords, Chow Tai Fook,
Budweiser APAC, Canadian Solar, UP Fintech). They still match "HK" / "Hong Kong". A test pins that every covered HK
and US-China name is on the list, so a new covered China name fails the suite until it is added. Futu (a Hong Kong
company operating mainly from Shenzhen, covered as US-China) is on the list; remove it if you disagree.

## Landing box routing (owner, 2026-12-05)

"China ai players" started an analysis of the words as a ticker: anything that was not a comparison or a question fell
through to a run. The box now routes in this order, and free text never starts a paid run by itself:

1. **Compare** -- a comparison or a peer set (`looksLikeCompare`). The button reads "Compare".
   "compare" (or 对比 / 比较) is always the verb, never a ticker: typed alone it switches the box to Compare, shows
   "Add two or more names..." and waits; Enter does nothing until names follow.
2. **Ask** -- ends in "?" or has 4+ words: answered as a market question. The button reads "Ask".
3. **Covered report** -- a covered name with a ready report opens it.
4. **Analyse** -- only a single symbol (`SYMBOL_ONLY`: AAPL, 9988, D05.SI, brk-b) starts a run. The button reads
   "Analyse" only then.
5. **Search** -- anything else with a space ("bank of america") is looked up; the company list opens and the user
   picks one (the pick fills in the symbol, so the next Enter analyses it). If nothing matches, it is answered as a
   market question. The button reads "Search".

**Intent words (owner, 2026-12-05).** "analyse NVDA" was treated as one ticker-like phrase. `lib/searchIntent.ts`
now strips the words around the company before routing, so the subject (not the sentence) goes through the steps
above:

* STRONG prefixes always mean "this company": analyse/analyze/analysis of, valuation of, fair value of, price target
  for, how much is, research on, deep dive on, evaluate, assess, tell me about, thoughts on, what do you think of,
  look at, pull up, report on, rating for, outlook for, and Chinese 分析 / 研究 / 估值 / 看看 / 查一下 / 报告. Politeness
  in front comes off first ("please can you analyse ...").
* WEAK prefixes are also ordinary words (check, run, value, open, show, find, get, review, quote, search): taken off
  only when a name follows, and the rest counts as a symbol only if typed like one ("check NVDA" analyses, "check
  point software" searches the full text first, then the remainder).
* Suffixes come off the end: "NVDA valuation", "tencent stock", "Apple's price target", "is nvda a buy", "腾讯股票".
* A lower-case single word longer than four letters ("nvidia", "tencent") is a company name: it opens the company list
  rather than starting a run on a guessed ticker. "nvda", "meta" and anything in capitals or with a digit stay symbols.
* Typed alone, "analyse" (or 分析 / valuation / research) switches the button to Analyse and shows "Add a ticker or
  company, e.g. analyse NVDA or analyse Tencent."; Enter does nothing.
* An intent phrase with a short subject is never a market question ("tell me about bank of america" searches); a long
  one still is ("tell me about the impact of tariffs on chips").
* A company name that clearly means one listing is its ticker ("Can you analyse chagee" -> CHA, "analyse tencent" ->
  0700.HK, "tell me about pop mart" -> 9992.HK): `confidentMatch` takes the first supported listing whose name, without
  corporate words (Holdings, Limited, Group, Inc...), equals what was typed. The box shows "✓ Chagee Holdings Limited",
  the button reads Analyse, and Enter opens its ready report or analyses it. Less exact names ("check point", "bank",
  "tencent music") still open the list.
* Mixed tickers and company names joined by and / & / , / vs / 和 ("Check Cha and Luckin coffee") are a comparison:
  `splitNames` splits short parts (at most three words each, so a sentence that merely contains "and" stays a
  question); when the whole text is not one company ("Procter and Gamble", "Johnson & Johnson" resolve as one), each
  part resolves to its exact ticker or the company its name clearly means (`resolveCompareParts`). The box shows
  "Compare CHA · LKNCY", the button reads Compare, and Enter opens /compare (no run, no credits; a name we hold no
  report on is listed as missing with the offer to run it).
* Names with only spaces between them ("Can you search Starbucks Chagee luckin") are a comparison too: `spacedNames`
  accepts 2-6 words with no sentence words (the, of, on, impact, what...), and `segmentNames` looks up every run of up
  to three words and keeps the cover with the fewest names (SBUX · CHA · LKNCY; "luckin coffee" stays one name). Inside
  a comparison a part may match by name prefix when every hit is the same company ("luckin" -> Luckin Coffee,
  `partMatch`); a single name that could start a paid run still needs the exact match. "check point software" stays
  one company (the list), "what is the impact of tariffs on chips" stays a question.
* Voice input: a mic button beside the box (only where the browser has speech recognition -- Chrome, Edge, Safari
  incl. iOS) fills the box as you speak (`lib/useSpeech.ts`, English or Chinese by the app language) and the words go
  through the same routing as typed ones; the closing full stop speech engines add is dropped. It never submits by
  itself: the button still says Analyse / Compare / Ask / Search and the user confirms. Denied microphone, no speech and
  failure each get a one-line hint.
* `/analysis/search` now matches Chinese names (`mcp_server.ZH_NAMES`), so 分析腾讯 lists 00700.HK.

**AI theme.** "ai" / "artificial intelligence" / "genai" / "人工智能" / "大模型" is a sector word. It matches the
AI-specific industries (AI / vision, AI infrastructure, neoclouds, hyperscalers, cloud computing, semiconductors)
plus `AI_THEME_LISTINGS` (Alibaba, Tencent, Baidu, all lines), which the owner edits like the China list: a "China
internet platform" profile alone (PDD, JD, Meituan) is not an AI player. Kingsoft Cloud (03896.HK, KC) and Horizon
Robotics (09660.HK) joined the China list with it.

## Who may compare (owner, 2026-12-04)

* `GET /reports/compare` and `GET /reports/compare/universe` are public reads (`auth_gate.PUBLIC_READ_PATTERNS`,
  GET only), the same way a covered report is. Signed out (no token, or an invalid one), they read **system reports
  only** (`web_runs.user_id IS NULL`), the `billing.anonymous_may_read` rule; a user's own run is never visible. While
  `billing.FREE_TIER["signed_out_reads"]` is off they return 401 to a signed-out caller.
* With a valid token they read system reports plus the caller's own, as before.
* `POST /reports/compare/narrative` stays signed-in (`require_user`).
* The frontend `/compare` route is public. Signed-out visitors reach it by URL or from the "Compare reports" button on
  the public Coverage page (the landing search itself is on `/report`, which still needs a sign-in). Opening a
  report goes to the public `#/report/<run_id>`. "Run an analysis of X" sends a signed-out visitor to sign in.
* Tests pin all of this: `test_signed_out_reads_system_reports_only` (a newer user-owned run on the same ticker and a
  user-only ticker never appear, and an invalid token reads as signed out),
  `test_signed_out_service_scope_never_reads_user_runs`, `test_signed_out_closed_when_free_tier_disallows`,
  `test_auth_gate_lists_compare_as_public_get_only`.

## Hide list (owner, 2026-12-04)

`readable_index` skips a `web_runs` row when its `run_id` or its `archive_run_id` is in `history_hidden_runs` (the
table holds archive run ids; `NULL` archive ids are guarded explicitly). A hidden run is neither a column nor a
history point, and the next newest readable report on that ticker is used instead (`test_hidden_runs_are_skipped`).

## Endpoint contract

The two GETs are optional-auth public reads (above); the narrative POST is signed-in. Blocking work runs in
`asyncio.to_thread`.

### `GET /reports/compare?q=<text>` or `?tickers=A,B,C`

```jsonc
{
  "query": {"text": "...", "kind": "tickers|peers|peers_of|none", "tickers": ["NVDA", "AMD"],
            "unresolved": ["..."], "truncated": 0, "peer_total": null,
            "peer": {"markets": ["SG"], "sectors": ["banks"], "of": null, "profile": null} },
  "rows": [{
    "ticker": "D05.SI", "name": "...", "market": "SG", "covered": false, "own_report": true,
    "run_id": "...", "run_at": "2026-11-28T14:58:11", "freshness": {"age_days": 6.3, "band": "fresh|aging|stale|unknown"},
    "currency": "SGD", "fx_to_usd": 0.75, "fx_fallback": false,
    "usd": {"price": 33.0, "target_12m": ..., "intrinsic_value": ..., "consensus_target": ...},   // null when no rate
    "rating": "Overweight", "rating_code": "OVERWEIGHT", "rating_plain": "Buy", "under_review": false,
    "price": 44.0, "price_as_of": "2026-11-28", "target_12m": ..., "intrinsic_value": ...,
    "upside_to_target_pct": ..., "upside_to_iv_pct": ..., "tsr_12m_pct": ..., "excess_return_bps": ...,
    "benchmark": "...", "benchmark_return_pct": ...,
    "scenarios": {"bear|base|bull": {"target_12m": ..., "intrinsic_value": ..., "probability": ...}},
    "consensus_target": ..., "consensus_currency": "SGD", "consensus_low": ..., "consensus_high": ...,
    "analyst_count": ..., "target_vs_consensus_pct": ...,
    "cost_of_capital_pct": ..., "growth_base_pct": ..., "fcf_margin_pct": ..., "terminal_growth_pct": ...,
    "terminal_value_share_pct": ..., "model_cagr10_pct": ..., "implied_cagr10_pct": ...,
    "legs": [{"method": "DCF", "weight": 0.25, "value": 267.47}],
    "multiples": {"pe": ..., "ev_ebitda": ..., "ev_revenue": ..., "pb": ..., "fcf_yield_pct": ..., "net_margin_pct": ..., "market_cap_usd": ...},
    "headline": "...", "risks": ["..."], "sector": "...", "profile": "...", "industry": "...",
    "change": {"rating_change": "...", "prior_rating": "...", "prior_target": ..., "prior_date": "..."},
    "history": [{"run_id": "...", "run_at": "...", "rating": "...", "rating_plain": "Hold", "target_12m": ..., "price": ...}],
    "hold_reason": null
  }],
  "missing": [{"ticker": "MOH", "reason": "no_report"}],
  "insights": [{"kind": "cheapest_vs_value", "tickers": ["A", "B"], "values": {"top": 30.0, "bottom": -5.0, "spread_pp": 35.0}}],
  "generated_at": "...", "limits": {"max_tickers": 8, "fresh_days": 7, "stale_days": 30},
  "narrative_enabled": false
}
```

* **Review holds** are applied on read, as the report applies them: rating "Under review", and target, intrinsic
  value, scenario targets and their USD lines set to null.
* **Estimate overrides** are applied on read, as `get_run_result` applies them: a run with an active override is
  re-read with it applied and is not cached.
* **Currency.** Every money field is in the listing (`trading_currency`) currency. `fx_to_usd` comes from
  `get_fx_rate_detail`. When no rate is available the USD figures are `null`, never 1.0.
* **Cache.** `compare_summaries (run_id PK, ticker, version, summary_json, created_at)` is a **new table**, created
  lazily with `CREATE TABLE IF NOT EXISTS`. No existing table is altered, so no `schema_guard` entry is needed.
  Bumping `EXTRACT_VERSION` re-reads older runs.

### `GET /reports/compare/universe`

Returns `[{ticker, name, market, currency, run_id, run_at, covered, sector, profile}]`: the names the user can
compare (system reports only when signed out). It reads `web_runs` columns only and powers the compare-mode
autocomplete.

### `POST /reports/compare/narrative` with body `{"tickers": [...2-8]}`

Signed-in only. Returns `{narrative, status}`, where `status` is one of `ok | disabled | too_few | unavailable | withheld | error`.
The server rebuilds the rows from the stored reports and never uses figures sent by the client. Results are cached
for 24 h per facts hash.

## Insight rules (deterministic, `report_compare.insights`)

| kind | rule |
|---|---|
| `cheapest_vs_value` | highest and lowest intrinsic value vs price; needs ≥2 rated rows |
| `top_target_upside` | highest and lowest upside to the 12-month target; omitted when its leader is the same as the one above |
| `widest_consensus_gap` | largest absolute (our target ÷ consensus − 1), same currency only |
| `growth_vs_implied` | largest and smallest (model 10-year growth − growth implied by the price, reverse DCF): most and least demanding assumptions |
| `widest_scenario_range` | (bull − bear 12-month target) ÷ price, highest and lowest |
| `cost_of_capital_spread` | when the cost of capital differs by ≥1 point |
| `rating_split` / `rating_same` | grouped on the Buy / Hold / Sell vocabulary, so an old "Buy" and a new "Overweight" count as one opinion |
| `rating_changed` | the report's own `change_attribution.prior`, else the previous readable report; on the plain vocabulary |
| `stale_reports` | report older than 30 days |
| `mixed_report_dates` | reports priced more than 14 days apart |
| `under_review` | names under an owner review hold |
| `mixed_currencies` | more than one listing currency; flags fallback FX and names with no rate |

Rows under review are excluded from the ranking rules. The page words each insight through i18n templates
(`insightText` in `ComparePage.tsx`), and the narrative reads the same insights as facts.

## Layouts

Both layouts use one matrix: metrics run down a sticky left column and each report is a column.
Screenshots were checked in the local preview against a copy of the local sqlite archive.

* **Desktop** (`max-w-7xl`): the column header shows logo, ticker, company, "Listed in SGD" and "Your report" when it
  is the user's own run. Clicking the header opens `#/report/<run_id>`. The label column is 200 px and report columns
  are at least 170 px. Below the search box sit the example chips, the "What stands out" card (with the AI summary
  button when it is enabled), the missing-names card, and then the matrix.
* **Mobile** (phone frame): the same page with a 112 px sticky label column and report columns of at least 140 px,
  scrolling sideways. Section headers span the full row and keep their title pinned left. Content clears the floating
  bottom nav.
* **Landing.** Typing "NVDA vs AV" switches the box to compare mode. The button reads "Compare", the company search
  and Pulse card step aside, and a dropdown offers only names with a stored report ("Report on file"). The hint
  "Compares our latest stored reports side by side. No new analysis, no credits." shows under the box. The rotating
  greeting gained "Try NVDA vs AMD to compare our reports."
* **Colour.** Monochrome throughout. Green and red appear only on upside figures (`Delta`, a price change). The
  freshness badge goes amber after a week, as on Coverage and History. The colour audit returns 0.
* **i18n.** All new strings go through `t()`, with 99 entries added to `zh.ts`. Chinese peer words parse server-side.

## Files

* `app/backend/services/report_compare.py`: parser, index, extraction and cache, rows, insights, narrative
* `app/backend/routes/compare.py`, registered in `app/backend/routes/__init__.py`
* `app/frontend/src/pages/ComparePage.tsx`, `src/lib/compareApi.ts`, `src/lib/compareQuery.ts`
* `app/frontend/src/pages/ReportPage.tsx`: landing compare mode; `src/App.tsx`: the `/compare` route (public);
  `src/pages/CoveragePage.tsx`: the "Compare reports" button
* `app/backend/auth_gate.py`: the two GET public-read patterns
* `app/frontend/src/components/report/LandingGreeting.tsx`, `src/i18n/zh.ts`
* `tests/test_report_compare.py`: 49 tests

## Owner decisions (2026-12-04)

1. **Who may compare:** yes, signed-out visitors compare covered (system) reports; see "Who may compare".
2. **AI summary:** off by default; `COMPARE_NARRATIVE=on` enables it; the button is hidden when off.
3. **Freshness bands:** unchanged. Fresh means under 7 days, stale means over 30 days, mixed-date means more than
   14 days apart.
4. **"China" peer region:** the explicit `CHINA_EXPOSURE_LISTINGS` list plus A/B shares; see "China exposure".
5. **Row cap:** unchanged at 8 names; peer sets show covered names first, then the most recent.
6. **USD line:** unchanged; stored figures are converted at today's rate.
7. **History hide list:** Compare skips hidden runs; see "Hide list".

## Open question

8. **Navigation.** Compare is reachable from the landing search, the Coverage page button and by URL. Do you want a
   menu entry (`nav-config.ts`) or a "Compare" action on History rows?
