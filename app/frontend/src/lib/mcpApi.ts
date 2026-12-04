/**
 * MCP connector (P3-11): personal access tokens for connecting our research to Claude / ChatGPT.
 * Backend: app/backend/routes/mcp.py (GET/POST /account/mcp-tokens, DELETE /account/mcp-tokens/{id}; server at /mcp).
 */
import { API_BASE_URL } from '@/config';
import { errorFromResponse } from '@/lib/tier';
import { getStoredToken } from '@/contexts/auth-context';

export interface McpToken {
  id: number;
  name: string;
  prefix: string;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  active: boolean;
}

export interface McpTokenSummary {
  tokens: McpToken[];
  usage: { period: string; calls: number; limit: number | null; plan: string; enforced: boolean };
  max_active: number;
  rate_limit_per_min: number;
}

function headers(json = false): HeadersInit {
  const token = getStoredToken();
  return { ...(json ? { 'Content-Type': 'application/json' } : {}), ...(token ? { Authorization: `Bearer ${token}` } : {}) };
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${API_BASE_URL}${path}`, init);
  if (!res.ok) throw await errorFromResponse(res);
  return res.json() as Promise<T>;
}

/** The MCP server URL users paste into Claude / ChatGPT: absolute, even when the API base is relative. */
// Branded connector address (owner, 2026-12-04): the production backend also answers on mcp.equitableresearch.app,
// so users never see the hosting provider's name. VITE_MCP_URL overrides; local/dev builds keep their own backend.
const PROD_API_HOST = 'ai-hedge-fund-production-7131.up.railway.app';
const PUBLIC_MCP_URL = 'https://mcp.equitableresearch.app/mcp';

export function mcpServerUrl(): string {
  const override = (import.meta.env.VITE_MCP_URL as string | undefined)?.trim();
  if (override) return override;
  try {
    const u = new URL(`${API_BASE_URL.replace(/\/$/, '')}/mcp`, window.location.href);
    return u.host === PROD_API_HOST ? PUBLIC_MCP_URL : u.toString();
  } catch {
    return `${API_BASE_URL}/mcp`;
  }
}

export function listMcpTokens(): Promise<McpTokenSummary> {
  return call('/account/mcp-tokens', { headers: headers() });
}

export function createMcpToken(name: string): Promise<{ token: string; token_info: McpToken; note: string }> {
  return call('/account/mcp-tokens', { method: 'POST', headers: headers(true), body: JSON.stringify({ name }) });
}

export function revokeMcpToken(id: number): Promise<{ revoked: boolean }> {
  return call(`/account/mcp-tokens/${id}`, { method: 'DELETE', headers: headers() });
}

// ── OAuth connections (owner, 2026-12-04): Claude / ChatGPT sign in instead of pasting a token ──

export interface McpConnection {
  id: number;
  client_name: string;
  created_at: string;
  last_used_at: string | null;
}

export interface OAuthRequestInfo {
  client_name: string;
  client_uri: string | null;
  redirect_host: string | null;
  scope: string;
  access: string[];
  never: string[];
  expires_at: string;
}

export function listMcpConnections(): Promise<{ connections: McpConnection[] }> {
  return call('/account/mcp-connections', { headers: headers() });
}

export function revokeMcpConnection(id: number): Promise<{ revoked: boolean }> {
  return call(`/account/mcp-connections/${id}`, { method: 'DELETE', headers: headers() });
}

export function getOAuthRequest(id: string): Promise<OAuthRequestInfo> {
  return call(`/oauth/requests/${encodeURIComponent(id)}`, { headers: headers() });
}

export function decideOAuthRequest(id: string, approve: boolean): Promise<{ redirect: string }> {
  return call(`/oauth/requests/${encodeURIComponent(id)}/decision`,
    { method: 'POST', headers: headers(true), body: JSON.stringify({ approve }) });
}
