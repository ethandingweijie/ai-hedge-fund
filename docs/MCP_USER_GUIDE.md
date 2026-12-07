# Equitable Research for Claude and ChatGPT

Bring Equitable's research into the assistant you already use. Once connected, Claude or ChatGPT can look up our
ratings, price targets, valuation models and filing alerts while it answers you, and cite the report it used.

It reads research; it never trades, never starts an analysis and never changes your account.

---

## 1. Set up

**Server URL** (the same for everyone; you sign in as yourself):

```
https://mcp.equitableresearch.app/mcp
```

You need an Equitable account (sign up at [equitableresearch.app](https://www.equitableresearch.app)) and a Claude or
ChatGPT plan that allows custom connectors.

### Claude (claude.ai, desktop and mobile)

1. Open **Settings → Connectors** and choose **Add custom connector**.
2. Name: `Equitable Research`. URL: the server URL above. Select **Add**.
3. Select **Connect**. A sign-in page opens: sign in to Equitable and choose **Allow**.
4. In a new chat, make sure the connector is switched on (the tools menu under the message box), then ask a question.

On Team and Enterprise plans an owner adds the connector once for the organisation; each member then connects their
own Equitable account.

### ChatGPT

1. Open **Settings → Apps & Connectors → Advanced** and turn on **Developer mode**.
2. Choose **Create**. Name: `Equitable Research`. URL: the server URL above. Authentication: **OAuth** (there is no
   client ID or secret to type).
3. Sign in to Equitable and choose **Allow**.
4. In a new chat, add the connector from the **+** menu and ask a question.

### Claude Code and other MCP clients

Clients that support OAuth need only the URL:

```
claude mcp add --transport http equitable https://mcp.equitableresearch.app/mcp
```

Then run `/mcp` in Claude Code and sign in. Clients without OAuth can use a personal access token instead: create one
in **Menu → Connections** and send it as `Authorization: Bearer <token>`. Treat it like a password.

### Disconnect

**Menu → Connections → Connected apps → Disconnect** in Equitable ends the connection immediately. Removing the
connector inside Claude or ChatGPT stops the assistant using it but does not revoke access; do both.

---

## 2. What the assistant can call

There are five tools. You do not call them yourself: ask in plain language and the assistant picks the tool.

| Tool | What it returns | Inputs |
|---|---|---|
| `search_coverage` | Companies you can read a report on: ticker, name, report date, rating, 12-month target, price at report and currency. | `query` (optional): ticker, company name or sector, e.g. `Semiconductor`, `tencent`, `0700.HK`. `limit` 1-50 (default 20). With no query it lists the most recent reports. |
| `get_report` | The latest report on one company: rating and the reason for it (including whether a cap moved it off the total-return rating, and the target band that keeps it Neutral), 12-month target, intrinsic value, upside and total return, the valuation methods and their weights, bull / base / bear scenarios, key risks, what would change the view, catalysts, the full thesis with each figure checked against the published numbers, data limitations, material filings since the report, numbered sources (the same numbers as the web report) with the sources behind each figure, and a link to the full report. | `ticker` (required) |
| `get_valuation` | The model behind that report: each method with its weight, value and inputs; how each multiple was derived (peer basket and adjustments); DCF assumptions (growth path, margins, cost of capital, terminal growth) and year-by-year projection; scenario values; sum-of-the-parts segments; consensus target range. A method worth more than five times, or less than a fifth of, the share price is flagged. | `ticker` (required) |
| `get_model` | The financial model behind the report: income statement, cash flow and balance sheet lines for the filed years and the five forecast years (bull and bear too when stored), whether the statements tie out, each assumption with its source and date, and for each forecast year whether it comes from company guidance, the street or the model's fade, and why. Fiscal years and currencies are labelled (a Hong Kong company may report in RMB while its shares trade in HKD). | `ticker` (required) |
| `get_filing_alerts` | Material regulatory filings since each report (SEC EDGAR, HKEXnews, TDnet, DART, cninfo), each judged against what the report assumed: date, form, title, severity, direction, why it matters and a link to the filing. | `ticker` (optional; omit for every company you follow: watchlist, holdings and reports you can read). `days` 1-180 (default 30). |

**Tickers** are written as listed: `AAPL`, `BRK.B`, `0700.HK` (or `700`), `D05.SI`, `7203.T`. If you are unsure, ask the assistant to search first.

**Which reports you can read:** Equitable's published coverage, plus the reports you ran yourself. Never another
user's reports.

---

## 3. Use cases

Ask the way you would ask an analyst. Naming Equitable helps the assistant choose the connector.

**Quick view on a stock**
> What's Equitable's rating on Tencent, and what would change it?

**Understand the number**
> Walk me through how Equitable gets to its Apple target. Which method carries the most weight, and what growth does
> the DCF assume?

**Compare names**
> Using Equitable, compare NVDA, AMD and AVGO: rating, upside to target and the biggest risk for each.

**Screen the coverage**
> Which semiconductor names does Equitable cover, and which has the most upside to its 12-month target?

**Stress-test a view**
> In Equitable's bear case for Sandisk, what has to go wrong, and what is the target then?

**Stay on top of filings**
> Any high-severity filings on my holdings in the last two weeks? Which ones contradict the last report?

**Prepare a note or meeting**
> Draft a one-page brief on UOB from Equitable's latest report, with the sources it cites.

---

## 4. What to note

- **Figures are as of the report date.** Each answer carries the report date and price at report; markets have moved
  since. For a fresh view, run a new analysis in the app.
- **Unrated and withheld reports.** Some reports publish no rating or target, for example when too little of the
  valuation could be computed or a figure failed a check. The assistant will say so; values are removed from their text
  and the financial model is not shown.
- **No report, no answer.** If we have not covered a company, the tools say so. The connector cannot start an
  analysis; run one in the app.
- **Read-only.** It cannot place trades, change your watchlist or holdings, or spend credits.
- **Limits.** Up to 60 requests a minute per connection. The Free plan includes 300 tool calls a month; paid plans
  are unlimited. Every question that looks something up counts as one call per tool used; connecting does not.
- **Sign-in lasts.** You stay connected (the assistant refreshes access in the background) until you disconnect or
  stop using it for 30 days.
- **Privacy.** The assistant sees only what the tools return for your question. Equitable does not see your chat.
- **Check the source.** Every answer links to the full report; open it before acting on anything.
- **Not investment advice.** Equitable's research is AI-generated, for information only, and does not consider your
  objectives, financial situation or needs.

---

## 5. Troubleshooting

| What you see | What to do |
|---|---|
| "Couldn't confirm the identity of the sign-in service" | Remove the connector and add it again with exactly `https://mcp.equitableresearch.app/mcp`. |
| "No report on X is available to you" | Search first (`search_coverage`) to get the exact ticker, or run an analysis of X in the app. |
| The assistant answers without using Equitable | Switch the connector on for the chat and name Equitable in the question. |
| "Too many requests" | Wait a minute; the limit is 60 requests a minute. |
| Monthly limit reached | Upgrade your plan in the app, or wait for the next calendar month (UTC). |
| Connector stopped working after a while | Disconnect and connect again; access lapses after 30 days unused. |
