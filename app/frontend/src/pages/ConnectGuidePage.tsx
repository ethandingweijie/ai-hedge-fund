/**
 * Public user manual for the Equitable Research connector (owner, 2026-12-04): set-up for Claude, ChatGPT and other
 * MCP clients, the four tools, use cases, what to note, troubleshooting. Readable before sign-in so it can be shared
 * as a link. Source of truth for the wording: docs/MCP_USER_GUIDE.md. Monochrome per lib/semanticColors.ts.
 */
import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { Check, Copy } from 'lucide-react';
import { mcpServerUrl } from '@/lib/mcpApi';

function H({ id, children }: { id?: string; children: React.ReactNode }) {
  return <h2 id={id} className="text-[17px] font-semibold text-foreground mt-10 mb-3 scroll-mt-6">{children}</h2>;
}
function H3({ children }: { children: React.ReactNode }) {
  return <h3 className="text-[14.5px] font-semibold text-foreground mt-5 mb-2">{children}</h3>;
}
function P({ children }: { children: React.ReactNode }) {
  return <p className="text-[13.5px] leading-relaxed text-foreground/85 mb-2">{children}</p>;
}
function Ol({ items }: { items: React.ReactNode[] }) {
  return <ol className="list-decimal pl-5 space-y-1 mb-2 text-[13.5px] leading-relaxed text-foreground/85">{items.map((x, i) => <li key={i}>{x}</li>)}</ol>;
}
function Ul({ items }: { items: React.ReactNode[] }) {
  return <ul className="list-disc pl-5 space-y-1.5 mb-2 text-[13.5px] leading-relaxed text-foreground/85">{items.map((x, i) => <li key={i}>{x}</li>)}</ul>;
}
function B({ children }: { children: React.ReactNode }) {
  return <span className="font-semibold text-foreground">{children}</span>;
}
function C({ children }: { children: React.ReactNode }) {
  return <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-[12px] text-foreground">{children}</code>;
}

function CopyLine({ value }: { value: string }) {
  const [done, setDone] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setDone(true);
      window.setTimeout(() => setDone(false), 1500);
    } catch { /* clipboard blocked: the value is selectable */ }
  };
  return (
    <div className="flex items-center gap-2 my-2">
      <code className="flex-1 min-w-0 overflow-x-auto whitespace-nowrap select-all rounded-md bg-muted px-3 py-2 font-mono text-[12.5px] text-foreground">
        {value}
      </code>
      <button type="button" onClick={copy} aria-label="Copy"
              className="shrink-0 h-9 px-3 rounded-md border border-border text-xs font-semibold flex items-center gap-1 hover:bg-muted transition-colors">
        {done ? <Check size={13} /> : <Copy size={13} />}
        {done ? 'Copied' : 'Copy'}
      </button>
    </div>
  );
}

const TOOLS: { name: string; returns: string; inputs: React.ReactNode }[] = [
  {
    name: 'search_coverage',
    returns: 'Companies you can read a report on: ticker, name, report date, rating, 12-month target, price at report and currency.',
    inputs: <>Optional <C>query</C>: a ticker, company name (English or Chinese) or sector. <C>limit</C> 1–50, default 20. With no query it lists the most recent reports.</>,
  },
  {
    name: 'get_report',
    returns: 'The latest report on one company: rating and why, 12-month target, intrinsic value, upside and total return, valuation methods and weights, bull / base / bear scenarios, key risks, thesis, data limitations, filings since the report, sources, and a link to the full report.',
    inputs: <>Required <C>ticker</C>. A company name also works when it matches one covered company.</>,
  },
  {
    name: 'get_valuation',
    returns: 'The model behind the report: each method with its weight, value and inputs; how each multiple was derived (peer basket and adjustments); DCF growth path, margins, cost of capital, terminal growth and year-by-year projection; scenarios; sum-of-the-parts segments; the consensus target range.',
    inputs: <>Required <C>ticker</C>.</>,
  },
  {
    name: 'get_filing_alerts',
    returns: 'Material filings since each report (SEC EDGAR, HKEXnews, TDnet, DART, cninfo), judged against what the report assumed: date, form, title, severity, direction, why it matters and a link.',
    inputs: <>Optional <C>ticker</C>; leave it out for every company you follow (watchlist, holdings and reports you can read). <C>days</C> 1–180, default 30.</>,
  },
];

const USE_CASES: { title: string; ask: string }[] = [
  { title: 'Quick view on a stock', ask: "What's Equitable's rating on Tencent, and what would change it?" },
  { title: 'Understand the number', ask: 'Walk me through how Equitable gets to its Apple target. Which method carries the most weight, and what growth does the DCF assume?' },
  { title: 'Compare names', ask: 'Using Equitable, compare NVDA, AMD and AVGO: rating, upside to target and the biggest risk for each.' },
  { title: 'Screen the coverage', ask: 'Which semiconductor names does Equitable cover, and which has the most upside to its 12-month target?' },
  { title: 'Stress-test a view', ask: "In Equitable's bear case for Sandisk, what has to go wrong, and what is the target then?" },
  { title: 'Stay on top of filings', ask: 'Any high-severity filings on my holdings in the last two weeks? Which ones contradict the last report?' },
  { title: 'Prepare a brief', ask: "Draft a one-page brief on UOB from Equitable's latest report, with the sources it cites." },
];

const TROUBLE: [string, string][] = [
  ["\"Couldn't confirm the identity of the sign-in service\"", 'Remove the connector and add it again with exactly the server URL above.'],
  ['"No report on X is available to you"', 'Ask the assistant to search first for the exact ticker, or run an analysis of X in the app.'],
  ['The assistant answers without Equitable', 'Switch the connector on for the chat and name Equitable in your question.'],
  ['"Too many requests"', 'Wait a minute: the limit is 60 requests a minute per connection.'],
  ['Monthly limit reached', 'Upgrade your plan in the app, or wait for the next calendar month (UTC).'],
  ['It stopped working after a while', 'Disconnect and connect again: access lapses after 30 days unused.'],
];

/** The manual itself: the public /connect page and the "Read me" tab in Menu > Connections both render this. */
export function ConnectGuide({ embedded = false }: { embedded?: boolean }) {
  const url = mcpServerUrl();
  return (
    <div className="text-foreground">
        {!embedded && <h1 className="text-2xl font-semibold tracking-tight">Equitable Research in Claude and ChatGPT</h1>}
        <p className={`${embedded ? 'text-[13px]' : 'text-[14px] mt-2'} leading-relaxed text-foreground/85`}>
          Bring our research into the assistant you already use. Once connected, Claude or ChatGPT can look up our
          ratings, price targets, valuation models and filing alerts while it answers you, and cite the report it used.
          It only reads research: it never trades, never starts an analysis and never changes your account.
        </p>
        {!embedded && (
        <nav className="flex flex-wrap items-center gap-x-4 gap-y-0 text-[13px] mt-4 text-muted-foreground">
          {[['setup', 'Set up'], ['tools', 'What it can call'], ['use-cases', 'Use cases'], ['notes', 'What to note'], ['help', 'Troubleshooting']].map(([id, label]) => (
            <a key={id} href={`#/connect`} onClick={(e) => { e.preventDefault(); document.getElementById(id)?.scrollIntoView({ behavior: 'smooth' }); }}
               className="hover:text-foreground underline-offset-2 hover:underline">{label}</a>
          ))}
        </nav>
        )}

        <H id="setup">1. Set up</H>
        <P><B>Server URL</B>: the same for everyone; each person signs in as themselves.</P>
        <CopyLine value={url} />
        <P>You need an Equitable account (<Link to="/login" className="underline underline-offset-2">sign up</Link>) and a
          Claude or ChatGPT plan that allows custom connectors.</P>

        <H3>Claude (web, desktop and mobile)</H3>
        <Ol items={[
          <>Open <B>Settings → Connectors</B> and choose <B>Add custom connector</B>.</>,
          <>Name: <C>Equitable Research</C>. URL: the server URL above. Select <B>Add</B>.</>,
          <>Select <B>Connect</B>, sign in to Equitable and choose <B>Allow</B>.</>,
          <>In a new chat, switch the connector on from the tools menu under the message box, then ask a question.</>,
        ]} />
        <P>On Team and Enterprise plans an owner adds the connector once; each member then connects their own Equitable account.</P>

        <H3>ChatGPT</H3>
        <Ol items={[
          <>Open <B>Settings → Apps &amp; Connectors → Advanced</B> and turn on <B>Developer mode</B>.</>,
          <>Choose <B>Create</B>. Name: <C>Equitable Research</C>. URL: the server URL above. Authentication: <B>OAuth</B> (no client ID or secret to type).</>,
          <>Sign in to Equitable and choose <B>Allow</B>.</>,
          <>In a new chat, add the connector from the <B>+</B> menu and ask a question.</>,
        ]} />

        <H3>Claude Code and other MCP clients</H3>
        <P>Clients that support OAuth need only the URL:</P>
        <CopyLine value={`claude mcp add --transport http equitable ${url}`} />
        <P>Then run <C>/mcp</C> in Claude Code and sign in. Clients without OAuth can use a personal access token instead:
          create one in <B>Menu → Connections</B> and send it as <C>Authorization: Bearer &lt;token&gt;</C>. Treat it like a password.</P>

        <H3>Disconnect</H3>
        <P><B>Menu → Connections → Connected apps → Disconnect</B> ends the connection immediately. Removing the connector
          inside Claude or ChatGPT stops the assistant using it but does not revoke access, so do both.</P>

        <H id="tools">2. What the assistant can call</H>
        <P>Four read-only tools. You never call them yourself: ask in plain language and the assistant picks the tool.</P>
        <div className="space-y-3 mt-3">
          {TOOLS.map((tl) => (
            <div key={tl.name} className="rounded-lg border border-border p-3.5">
              <p className="font-mono text-[13px] font-semibold text-foreground">{tl.name}</p>
              <p className="text-[13px] leading-relaxed text-foreground/85 mt-1">{tl.returns}</p>
              <p className="text-[12.5px] leading-relaxed text-muted-foreground mt-1.5">{tl.inputs}</p>
            </div>
          ))}
        </div>
        <P><span className="block mt-3" /><B>Tickers</B> are written as listed: <C>AAPL</C>, <C>BRK.B</C>, <C>0700.HK</C> (or <C>700</C>),{' '}
          <C>D05.SI</C>, <C>7203.T</C>. A US listing of a Hong Kong-covered company (for example <C>BABA</C>) leads to
          its Hong Kong report.</P>
        <P><B>Which reports you can read:</B> our published coverage plus the reports you ran yourself, never another user's.</P>

        <H id="use-cases">3. Use cases</H>
        <P>Ask the way you would ask an analyst. Naming Equitable helps the assistant choose the connector.</P>
        <div className="space-y-2.5 mt-3">
          {USE_CASES.map((u) => (
            <div key={u.title} className="border-l-2 border-border pl-3">
              <p className="text-[12px] font-semibold text-muted-foreground">{u.title}</p>
              <p className="text-[13.5px] leading-relaxed text-foreground">“{u.ask}”</p>
            </div>
          ))}
        </div>

        <H id="notes">4. What to note</H>
        <Ul items={[
          <><B>Figures are as of the report date.</B> Each answer carries the report date and the price at report; markets have moved since. For a fresh view, run a new analysis in the app.</>,
          <><B>Unrated and withheld reports</B> publish no rating, target or valuation figures, for example when too little of the valuation could be computed or a figure failed a check. The assistant is told the reason.</>,
          <><B>No report, no answer.</B> If we have not covered a company the tools say so; the connector cannot start an analysis.</>,
          <><B>Read-only.</B> It cannot trade, change your watchlist or holdings, or spend credits.</>,
          <><B>Limits.</B> Up to 60 requests a minute per connection. The Free plan includes 300 tool calls a month; paid plans are unlimited. Each tool the assistant uses counts as one call; connecting does not.</>,
          <><B>You stay connected</B> (the assistant refreshes access in the background) until you disconnect or leave it unused for 30 days.</>,
          <><B>Privacy.</B> The assistant receives only what the tools return for your question. We do not see your chat.</>,
          <><B>Check the source.</B> Every answer links to the full report; open it before acting on anything.</>,
          <><B>Not investment advice.</B> Our research is AI-generated, for information only, and does not consider your objectives, financial situation or needs.</>,
        ]} />

        <H id="help">5. Troubleshooting</H>
        <div className="divide-y divide-border border-y border-border">
          {TROUBLE.map(([q, a]) => (
            <div key={q} className="py-2.5 sm:flex sm:gap-4">
              <p className="text-[13px] font-semibold text-foreground sm:w-2/5 shrink-0">{q}</p>
              <p className="text-[13px] leading-relaxed text-foreground/85 mt-0.5 sm:mt-0">{a}</p>
            </div>
          ))}
        </div>

        <p className="text-xs text-muted-foreground mt-8">
          See also our <Link to="/legal/terms" className="underline underline-offset-2">Terms</Link> and{' '}
          <Link to="/legal/privacy" className="underline underline-offset-2">Privacy Policy</Link>.
        </p>
    </div>
  );
}

export function ConnectGuidePage() {
  const navigate = useNavigate();
  return (
    <div className="min-h-screen bg-background text-foreground">
      <div className="max-w-2xl mx-auto px-4 pt-8 pb-32">
        <button type="button" onClick={() => navigate(-1)} className="text-xs text-muted-foreground hover:text-foreground mb-4">← Back</button>
        <ConnectGuide />
      </div>
    </div>
  );
}

export default ConnectGuidePage;
