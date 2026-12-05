/**
 * Landing search: when does the text ask for a comparison of stored reports (2026-12-04)?
 *
 * The server reads the query authoritatively (app/backend/services/report_compare.parse_query); this only decides,
 * as the user types, whether the box routes to the Compare page instead of a company search, a market question or a
 * new analysis. It errs towards NOT hijacking: a company name such as "Johnson & Johnson" or "Bank of America"
 * stays a company search.
 *
 * Reads as a comparison when the text
 *   - starts with "compare" / "对比" / "比较";
 *   - names peers: "peers of NVDA", "NVDA peers";
 *   - joins two or more names with vs / versus ("NVDA vs AMD", "Apple versus Microsoft");
 *   - lists two or more tickers ("MOH UNH CVS", "NVDA, AMD & AVGO") -- capitals as typed, or tickers we hold a report on;
 *   - is a peer set made only of market and sector words, with at least one sector ("China internet",
 *     "Singapore banks", "US semis", "China AI players", "香港 银行").
 */

const MARKET_WORDS = [
  'us', 'u.s.', 'usa', 'american', 'america', 'united states', 'hk', 'hong kong', 'hongkong', 'sg', 'singapore',
  'singaporean', 'china', 'chinese', 'japan', 'japanese', 'korea', 'korean', 'south korea',
  '美国', '美股', '香港', '港股', '新加坡', '中国', '中概', '中概股', '日本', '韩国',
];
const SECTOR_WORDS = [
  'bank', 'banks', 'banking', 'lenders', 'insurer', 'insurers', 'insurance', 'internet', 'e-commerce', 'ecommerce',
  'platform', 'platforms', 'semis', 'semi', 'semiconductor', 'semiconductors', 'chip', 'chips', 'chipmakers',
  'software', 'saas', 'healthcare', 'health care', 'pharma', 'pharmaceuticals', 'biotech', 'biopharma', 'drugmakers',
  'managed care', 'reit', 'reits', 'real estate', 'property', 'properties', 'telco', 'telcos', 'telecom', 'telecoms',
  'energy', 'oil', 'utilities', 'power', 'auto', 'autos', 'automakers', 'carmakers', 'evs', 'consumer', 'retail',
  'retailers', 'crypto', 'bitcoin', 'industrials', 'financials', 'tech', 'technology',
  'ai', 'a.i.', 'artificial intelligence', 'genai', 'gen ai',
  '银行', '保险', '互联网', '半导体', '芯片', '软件', '医药', '医疗', '房地产', '电信', '能源', '汽车', '消费', '加密',
  '工业', '金融', '科技', '人工智能', '大模型',
];
// "of" / "the" are not filler: "Bank of America" is a company, not a peer set.
const FILLER = new Set(['in', 'all', 'stocks', 'names', 'companies', 'shares', 'sector', 'listed', 'big',
  'large', 'top', 'leading', 'major', 'giants', 'players']);

const PREFIX = /^\s*(?:(?:compare|comparing)\b|对比|比较)/i;
const PEERS = /^\s*(?:(?:peers?|comps|competitors?|rivals?)\s+(?:of|for|to)\s+\S+|\S+\s+(?:peers?|competitors?|rivals?|同业|同行))\s*$/i;
const VS = /\s+(?:vs\.?|versus)\s+/i;
const LIST_SEP = /\s*(?:,|，|、|\s&\s|\s\+\s|\s+and\s+)\s*|\s+/;
const TICKER = /^[A-Za-z0-9]{1,6}(?:[.-][A-Za-z0-9]{1,3})?$/;

function tickerShaped(tok: string, known?: Set<string>): boolean {
  if (!TICKER.test(tok)) return false;
  if (known && known.has(tok.toUpperCase())) return true;
  // Capitals as typed, or a digit (9988, D05.SI); a lower-case word is a company name, not a symbol.
  return /\d/.test(tok) || (tok === tok.toUpperCase() && /[A-Z]/.test(tok));
}

/** Market / sector words only, with at least one sector: a peer set. */
export function looksLikePeerSet(text: string): boolean {
  let rest = ` ${text.toLowerCase()} `;
  let sector = false;
  const strip = (words: string[], isSector: boolean) => {
    for (const w of [...words].sort((a, b) => b.length - a.length)) {
      const cjk = /[一-鿿]/.test(w);
      // No look-behind (older iOS Safari rejects it): the word must sit between non-alphanumerics.
      const esc = w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      const re = cjk ? new RegExp(esc, 'g') : new RegExp(`([^a-z0-9])${esc}(?=[^a-z0-9])`, 'g');
      if (re.test(rest)) {
        if (isSector) sector = true;
        rest = rest.replace(re, cjk ? ' ' : '$1 ');
      }
    }
  };
  strip(SECTOR_WORDS, true);
  strip(MARKET_WORDS, false);
  const left = rest.split(/\s+/).filter((w) => w && !FILLER.has(w));
  return sector && left.length === 0;
}

/** "compare" / "对比" typed with no names after it yet. */
export function bareCompare(text: string): boolean {
  const t = text.trim();
  return PREFIX.test(t) && t.replace(PREFIX, '').replace(/^[\s:：]+/, '').trim().length === 0;
}

export function looksLikeCompare(text: string, known?: Set<string>): boolean {
  const t = text.trim();
  if (!t || t.length > 200) return false;
  // "compare" is always the verb, never a ticker (owner, 2026-12-05) -- even on its own, before any names are typed.
  if (PREFIX.test(t)) return true;
  if (t.endsWith('?')) return false;                       // a question goes to the market-question card
  if (PEERS.test(t)) return true;
  if (VS.test(t)) return t.split(VS).filter((p) => p.trim()).length >= 2;
  const parts = t.split(LIST_SEP).filter(Boolean);
  if (parts.length >= 2 && parts.every((p) => tickerShaped(p, known))) return true;
  return looksLikePeerSet(t);
}

/** The token being typed (after the last separator), for autocomplete in compare mode. */
export function lastToken(text: string): { head: string; token: string } {
  const m = /^(.*?(?:\s+(?:vs\.?|versus|and)\s+|[,，、&+]\s*|\s+))?([^\s,，、&+]*)$/i.exec(text);
  if (!m) return { head: text, token: '' };
  return { head: m[1] ?? '', token: m[2] ?? '' };
}
