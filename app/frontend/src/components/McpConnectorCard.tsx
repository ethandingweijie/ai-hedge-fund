/**
 * "Connect to Claude / ChatGPT" (P3-11, owner 2026-12-03; OAuth sign-in 2026-12-04): the server URL to add as a
 * connector (the assistant then opens our sign-in and consent page), the connected apps with Disconnect, and
 * personal access tokens for clients that take a header (Claude Code).
 * Monochrome per lib/semanticColors.ts: no green/red here (errors are full-contrast text).
 */
import { useCallback, useEffect, useState } from 'react';
import { Check, Copy, KeyRound, Plug } from 'lucide-react';
import { Link } from 'react-router-dom';
import { useI18n } from '@/i18n';
import { parseBackendIso } from '@/lib/utils';
import {
  createMcpToken, listMcpConnections, listMcpTokens, mcpServerUrl, revokeMcpConnection, revokeMcpToken,
  type McpConnection, type McpTokenSummary,
} from '@/lib/mcpApi';

function CopyButton({ value, label }: { value: string; label: string }) {
  const { t } = useI18n();
  const [done, setDone] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setDone(true);
      window.setTimeout(() => setDone(false), 1500);
    } catch { /* clipboard blocked: the value is selectable */ }
  };
  return (
    <button type="button" onClick={copy} aria-label={t(label)}
            className="shrink-0 h-8 px-2.5 rounded-md border border-border text-xs font-semibold flex items-center gap-1 hover:bg-muted transition-colors">
      {done ? <Check size={13} /> : <Copy size={13} />}
      {done ? t('Copied') : t('Copy')}
    </button>
  );
}

function CodeLine({ value, label }: { value: string; label: string }) {
  return (
    <div className="flex items-center gap-2">
      <code className="flex-1 min-w-0 truncate select-all rounded-md bg-muted px-2.5 py-1.5 font-mono text-xs text-foreground">
        {value}
      </code>
      <CopyButton value={value} label={label} />
    </div>
  );
}

const fmtDate = (iso: string | null) =>
  iso ? parseBackendIso(iso).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' }) : null;

export function McpConnectorCard() {
  const { t } = useI18n();
  const [summary, setSummary] = useState<McpTokenSummary | null>(null);
  const [name, setName] = useState('');
  const [fresh, setFresh] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [confirmId, setConfirmId] = useState<number | null>(null);
  const [connections, setConnections] = useState<McpConnection[] | null>(null);
  const [confirmConn, setConfirmConn] = useState<number | null>(null);
  const url = mcpServerUrl();
  const cliCmd = `claude mcp add --transport http equitable ${url} --header "Authorization: Bearer <token>"`;

  const load = useCallback(() => {
    listMcpTokens().then(setSummary).catch((e) => setErr(e instanceof Error ? e.message : String(e)));
    listMcpConnections().then((r) => setConnections(r.connections)).catch(() => setConnections([]));
  }, []);
  useEffect(() => { load(); }, [load]);

  const create = async () => {
    setBusy(true); setErr(null);
    try {
      const res = await createMcpToken(name.trim() || 'Claude / ChatGPT');
      setFresh(res.token);
      setName('');
      load();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (id: number) => {
    setErr(null);
    try { await revokeMcpToken(id); setConfirmId(null); load(); }
    catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };

  const disconnect = async (id: number) => {
    setErr(null);
    try { await revokeMcpConnection(id); setConfirmConn(null); load(); }
    catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };

  const usage = summary?.usage;
  return (
    <div className="px-4 py-4 space-y-4">
      <div className="flex items-start gap-3">
        <Plug size={18} strokeWidth={1.8} className="mt-0.5 text-muted-foreground shrink-0" />
        <div className="min-w-0">
          <p className="text-sm font-semibold text-foreground">{t('Connect to Claude / ChatGPT')}</p>
          <p className="text-xs text-muted-foreground leading-relaxed">
            {t('Ask Claude or ChatGPT about the companies we cover: they read our ratings, targets, valuations, risks and filing alerts, with sources. Read-only.')}
          </p>
        </div>
      </div>

      <div className="space-y-1.5">
        <p className="text-xs font-semibold text-muted-foreground/60">{t('Server URL')}</p>
        <CodeLine value={url} label="Copy server URL" />
        <p className="text-xs text-muted-foreground leading-relaxed">
          {t('Add this URL as a connector in Claude or ChatGPT. It opens our sign-in, you choose Allow, and you are connected: no token to copy.')}
        </p>
        <Link to="/connect" className="inline-block text-xs font-semibold text-foreground underline underline-offset-2">
          {t('Read the guide: set-up, what it can do, use cases')}
        </Link>
      </div>

      <div className="space-y-2">
        <p className="text-xs font-semibold text-muted-foreground/60">{t('Connected apps')}</p>
        {connections && connections.length === 0 && (
          <p className="text-xs text-muted-foreground">{t('None yet.')}</p>
        )}
        {connections && connections.length > 0 && (
          <ul className="divide-y divide-border/60 rounded-md border border-border/70">
            {connections.map((c) => (
              <li key={c.id} className="flex items-center gap-3 px-3 py-2">
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium text-foreground truncate">{c.client_name}</p>
                  <p className="text-xs text-muted-foreground truncate">
                    {t('connected')} {fmtDate(c.created_at)}
                    {c.last_used_at ? ` · ${t('last used')} ${fmtDate(c.last_used_at)}` : ` · ${t('never used')}`}
                  </p>
                </div>
                {confirmConn === c.id ? (
                  <div className="flex gap-1.5 shrink-0">
                    <button type="button" onClick={() => setConfirmConn(null)}
                            className="h-7 px-2.5 rounded-full text-xs font-semibold border border-border">{t('Cancel')}</button>
                    <button type="button" onClick={() => disconnect(c.id)}
                            className="h-7 px-2.5 rounded-full text-xs font-semibold bg-primary text-primary-foreground">{t('Disconnect')}</button>
                  </div>
                ) : (
                  <button type="button" onClick={() => setConfirmConn(c.id)}
                          className="shrink-0 h-7 px-2.5 rounded-full text-xs font-semibold border border-border hover:bg-muted">
                    {t('Disconnect')}
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>

      {fresh && (
        <div className="rounded-lg border border-foreground/60 bg-muted/40 p-3 space-y-2">
          <p className="text-xs font-semibold text-foreground">{t('Your new token: copy it now, it is shown only once.')}</p>
          <CodeLine value={fresh} label="Copy token" />
          <p className="text-xs text-muted-foreground">{t('Anyone with this token can read your research. Revoke it below if it leaks.')}</p>
          <button type="button" onClick={() => setFresh(null)} className="text-xs font-semibold underline text-foreground">
            {t('Done')}
          </button>
        </div>
      )}

      <div className="space-y-2">
        <p className="text-xs font-semibold text-muted-foreground/60">{t('Access tokens (Claude Code and other clients that take a header)')}</p>
        <div className="flex gap-2">
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={60} placeholder={t('Token name, e.g. Claude desktop')}
                 className="flex-1 min-w-0 h-9 px-3 text-sm rounded-md bg-card border border-border focus:outline-none focus:border-foreground" />
          <button type="button" onClick={create} disabled={busy}
                  className="shrink-0 h-9 px-3 rounded-full text-xs font-semibold bg-primary text-primary-foreground disabled:opacity-40 flex items-center gap-1.5">
            <KeyRound size={13} /> {busy ? t('Creating…') : t('Create token')}
          </button>
        </div>
        {summary && summary.tokens.length === 0 && (
          <p className="text-xs text-muted-foreground">{t('No tokens yet.')}</p>
        )}
        {summary && summary.tokens.length > 0 && (
          <ul className="divide-y divide-border/60 rounded-md border border-border/70">
            {summary.tokens.map((tk) => (
              <li key={tk.id} className="flex items-center gap-3 px-3 py-2">
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium text-foreground truncate">{tk.name}</p>
                  <p className="text-xs text-muted-foreground font-mono truncate">
                    {tk.prefix}… · {t('created')} {fmtDate(tk.created_at)}
                    {tk.last_used_at ? ` · ${t('last used')} ${fmtDate(tk.last_used_at)}` : ` · ${t('never used')}`}
                  </p>
                </div>
                {confirmId === tk.id ? (
                  <div className="flex gap-1.5 shrink-0">
                    <button type="button" onClick={() => setConfirmId(null)}
                            className="h-7 px-2.5 rounded-full text-xs font-semibold border border-border">{t('Cancel')}</button>
                    <button type="button" onClick={() => revoke(tk.id)}
                            className="h-7 px-2.5 rounded-full text-xs font-semibold bg-primary text-primary-foreground">{t('Revoke')}</button>
                  </div>
                ) : (
                  <button type="button" onClick={() => setConfirmId(tk.id)}
                          className="shrink-0 h-7 px-2.5 rounded-full text-xs font-semibold border border-border hover:bg-muted">
                    {t('Revoke')}
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
        {usage && (
          <p className="text-xs text-muted-foreground tabular-nums">
            {t('This month')}: {usage.calls}{usage.limit != null ? ` / ${usage.limit}` : ''} {t('tool calls')}
            {usage.limit == null ? ` (${t('unlimited')})` : ''}
          </p>
        )}
        {err && <p className="text-xs font-semibold text-foreground">{err}</p>}
      </div>

      <details className="group">
        <summary className="cursor-pointer text-xs font-semibold text-foreground">{t('Set up in Claude')}</summary>
        <ol className="mt-2 ml-4 list-decimal space-y-1.5 text-xs text-muted-foreground leading-relaxed">
          <li>{t('Claude app or claude.ai: Settings > Connectors > Add custom connector, paste the server URL, then Connect. Sign in here and choose Allow.')}</li>
          <li>
            {t('Claude Code: create a token above and run this, replacing <token> with yours.')}
            <div className="mt-1"><CodeLine value={cliCmd} label="Copy command" /></div>
          </li>
          <li>{t('Ask, for example: "What is the rating and target on AAPL, and why?"')}</li>
        </ol>
      </details>
      <details className="group">
        <summary className="cursor-pointer text-xs font-semibold text-foreground">{t('Set up in ChatGPT')}</summary>
        <ol className="mt-2 ml-4 list-decimal space-y-1.5 text-xs text-muted-foreground leading-relaxed">
          <li>{t('Settings > Apps & Connectors > Advanced settings: turn on Developer mode.')}</li>
          <li>{t('Create a connector with the server URL and OAuth authentication, then sign in here and choose Allow.')}</li>
          <li>{t('In a chat, enable the connector from the tools menu and ask about a covered company.')}</li>
        </ol>
      </details>
      <p className="text-[11px] text-muted-foreground/80 leading-relaxed">
        {t('Read-only: assistants never start analyses, spend credits or change your account. Not investment advice.')}
      </p>
    </div>
  );
}
