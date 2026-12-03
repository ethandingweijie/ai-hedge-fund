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
export function mcpServerUrl(): string {
  try {
    return new URL(`${API_BASE_URL.replace(/\/$/, '')}/mcp`, window.location.href).toString();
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
