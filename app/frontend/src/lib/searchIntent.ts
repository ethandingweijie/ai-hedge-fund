/**
 * Landing search: natural-language intent words around a company (owner, 2026-12-05).
 *
 * "analyse nvidia", "can you value AAPL", "tell me about Tencent", "NVDA valuation", "分析 腾讯" all mean "this
 * company": the words around the name are stripped and the rest is routed exactly like a bare ticker or company
 * name (open its report, pick it from the company list, or analyse it). "compare" is handled by compareQuery.ts.
 *
 * Two strengths of prefix:
 *   - STRONG words are always intent ("analyse", "valuation of", "tell me about", "分析"). Stripped whenever a
 *     subject follows; typed alone they switch the box to Analyse and wait for a name.
 *   - WEAK words are also ordinary words or tickers ("check", "run", "value", "open", "show"): stripped only when
 *     something follows, and then the subject must look like a symbol as typed (capitals or a digit) to be treated
 *     as one -- "check point" stays a company search for Check Point, "check NVDA" analyses NVDA. The caller searches
 *     the full text first and falls back to the subject (see subjectCandidates).
 */

const POLITE = [
  'please', 'pls', 'plz', 'can you', 'could you', 'would you', 'will you', 'can u', 'could u', 'i want to',
  'i would like to', "i'd like to", 'i want', 'help me', 'help me to', 'lets', "let's", 'kindly', 'quickly',
  '请', '帮我', '帮忙', '麻烦', '给我', '我想',
];

const STRONG = [
  // analyse
  'analyse', 'analyze', 'analysing', 'analyzing', 'analysis of', 'analysis on', 'analysis for', 'analysis',
  'run an analysis on', 'run an analysis of', 'run analysis on', 'run a full analysis on', 'full analysis of',
  'do an analysis on', 'do an analysis of', 'new analysis of', 'new analysis on', 'fresh analysis of',
  // value
  'valuation of', 'valuation for', 'valuation on', 'valuation', 'value of', 'fair value of', 'fair value for',
  'intrinsic value of', 'intrinsic value for', 'price target for', 'price target of', 'price target on',
  'target price for', 'target price of', 'how much is', 'how much is it worth', 'what is the value of',
  // research
  'research on', 'research', 'deep dive on', 'deep dive into', 'deep dive', 'dive into', 'dig into',
  'a deep dive on', 'do a deep dive on', 'investigate', 'study', 'evaluate', 'assess', 'appraise',
  // read about
  'tell me about', 'tell me more about', 'what about', 'how about', 'thoughts on', 'your thoughts on',
  'what do you think of', 'what do you think about', 'what are your thoughts on', 'view on', 'your view on',
  'opinion on', 'your opinion on', 'take on', 'your take on', 'look at', 'take a look at', 'have a look at',
  'look into', 'look up', 'pull up', 'bring up', 'report on', 'report for', 'the report on', 'the report for',
  'rating on', 'rating for', 'rate', 'is it time to buy', 'outlook for', 'outlook on', 'update on',
  // Chinese
  '分析一下', '分析', '深度分析', '研究一下', '研究', '估值', '看一下', '看看', '查看', '查一下', '查询', '评估',
  '报告', '研报', '打开',
];

const WEAK = [
  'check', 'check out', 'run', 'value', 'open', 'show', 'show me', 'find', 'get', 'give me', 'review', 'cover',
  'quote', 'quote for', 'search', 'search for', 'lookup', 'research', 'stock', 'ticker', 'about', 'on',
];

const SUFFIX = [
  'analysis', 'valuation', 'fair value', 'intrinsic value', 'price target', 'target price', 'report', 'research',
  'deep dive', 'stock', 'stocks', 'shares', 'share price', 'stock price', 'equity', 'outlook', 'rating', 'please',
  'for me', 'now', 'today', 'worth', 'worth it', 'a buy', 'a good buy',
  '分析', '估值', '研报', '报告', '股票', '股价', '怎么样', '如何',
];

// Words for which a bare entry (no subject yet) means "I want to analyse something".
const BARE_VERBS = new Set(['analyse', 'analyze', 'analysis', 'valuation', 'research', 'deep dive', '分析', '估值',
  '研究', '深度分析']);

const esc = (w: string) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const cjk = (w: string) => /[一-鿿]/.test(w);
// Longest first so "analysis of" wins over "analysis".
const byLen = (a: string, b: string) => b.length - a.length;

function prefixRe(words: string[]): RegExp {
  const alts = [...words].sort(byLen).map((w) => (cjk(w) ? esc(w) : `${esc(w)}(?=$|[\\s:：,，])`));
  return new RegExp(`^\\s*(?:${alts.join('|')})[\\s:：,，]*`, 'i');
}
function suffixRe(words: string[]): RegExp {
  const alts = [...words].sort(byLen).map((w) => (cjk(w) ? esc(w) : `(?<=^|\\s)${esc(w)}`));
  return new RegExp(`[\\s:：,，]*(?:${alts.join('|')})\\s*[?？.!。！]*\\s*$`, 'i');
}

const POLITE_RE = prefixRe(POLITE);
const STRONG_RE = prefixRe(STRONG);
const WEAK_RE = prefixRe(WEAK);
let SUFFIX_RE: RegExp | null = null;
function suffixReSafe(): RegExp | null {
  // Look-behind is unsupported on older iOS Safari: build lazily and fall back to no suffix stripping.
  if (SUFFIX_RE) return SUFFIX_RE;
  try { SUFFIX_RE = suffixRe(SUFFIX); } catch { SUFFIX_RE = null; }
  return SUFFIX_RE;
}
// Articles and possessives left after the verb: "analyse the stock of Apple", "Apple's valuation".
const LEAD_FILLER = /^\s*(?:the\s+stock\s+of|the\s+shares\s+of|shares\s+of|stock\s+of|the|a|an|company)\s+/i;
const POSSESSIVE = /['’]s$/i;

export type SearchIntent = {
  /** The text with the intent words removed ("nvidia", "NVDA", "bank of america"). Same as the input when none. */
  subject: string;
  /** 'strong' / 'weak' when a verb or suffix was stripped, otherwise null. */
  strength: 'strong' | 'weak' | null;
  /** Only intent words, no company yet ("analyse", "please analyse", "分析"). */
  bare: boolean;
};

export function parseIntent(text: string): SearchIntent {
  const raw = (text || '').trim();
  let s = raw;
  let strength: SearchIntent['strength'] = null;
  // Politeness and stacked verbs: "please can you analyse ..." -- loop until nothing more comes off the front.
  for (let i = 0; i < 4; i++) {
    const before = s;
    s = s.replace(POLITE_RE, '');
    const strong = s.match(STRONG_RE);
    if (strong) { s = s.slice(strong[0].length); strength = 'strong'; }
    if (s === before) break;
  }
  const bareStrong = strength === 'strong' && !s.trim();
  if (!strength) {
    const weak = s.match(WEAK_RE);
    if (weak && s.slice(weak[0].length).trim()) { s = s.slice(weak[0].length); strength = 'weak'; }
  }
  const sfx = suffixReSafe();
  if (sfx && s.trim()) {
    const cut = s.replace(sfx, '');
    if (cut.trim() && cut !== s) { s = cut; strength = strength ?? 'strong'; }
  }
  s = s.replace(LEAD_FILLER, '').replace(POSSESSIVE, '').replace(/[?？.!。！]+$/, '').trim();
  const bareWord = BARE_VERBS.has(raw.toLowerCase().replace(/[\s:：]+$/, ''));
  return { subject: s || (bareStrong ? '' : raw), strength, bare: bareStrong || bareWord };
}

/** A single symbol as the subject (AAPL, 9988, D05.SI, brk-b, nvda). After a WEAK verb it must be typed like a
 *  symbol (capitals, a digit or a dot) -- "check point" is a company name, "check NVDA" is a symbol. */
export function subjectIsSymbol(intent: SearchIntent): boolean {
  const s = intent.subject;
  if (!/^[A-Za-z0-9.\-]{1,12}$/.test(s)) return false;
  const typedAsSymbol = /[\d.]/.test(s) || (s === s.toUpperCase() && /[A-Z]/.test(s));
  if (intent.strength === 'weak') return typedAsSymbol;
  // A lower-case word longer than four letters is a company name ("nvidia", "apple", "tencent"), not a symbol:
  // it opens the company list instead of starting a run on a ticker that may not exist. "nvda" / "meta" stay symbols.
  return typedAsSymbol || s.length <= 4;
}

// Corporate words that do not tell two companies apart ("Chagee Holdings Limited" = "chagee").
const CORP_WORDS = new Set(['holdings', 'holding', 'limited', 'ltd', 'inc', 'incorporated', 'corporation', 'corp',
  'co', 'company', 'group', 'plc', 'international', 'intl', 'sa', 'ag', 'nv', 'se', 'the', 'class', 'ordinary',
  'shares', 'adr', 'ads', 'and', 'com']);

/** A company name reduced to what identifies it: lower case, no punctuation, no corporate words, no spaces
 *  ("Pop Mart International Group L" -> "popmart", "NVIDIA Corporation" -> "nvidia"). */
export function nameKey(name: string): string {
  const words = (name || '').toLowerCase().replace(/[^a-z0-9\s]/g, ' ').split(/\s+/).filter(Boolean);
  // Search providers cut names at 30 characters; a dangling single letter ("... Group L") is that cut.
  while (words.length > 1 && words[words.length - 1].length === 1) words.pop();
  return words.filter((w) => !CORP_WORDS.has(w)).join('');
}

/** The one company a typed name clearly means (owner, 2026-12-05: "Can you analyse chagee" must find CHA without a
 *  pick). The first supported listing whose name, without corporate words, equals what was typed ("chagee",
 *  "tencent", "pop mart", "nvidia"). Anything less exact ("check point", "bank") still opens the list. */
export function confidentMatch<T extends { ticker: string; name?: string | null }>(
  hits: T[], subject: string, supported: (h: T) => boolean,
): T | null {
  const key = nameKey(subject);
  if (key.length < 3) return null;
  return hits.find((h) => supported(h) && nameKey(h.name || '') === key) ?? null;
}

const NAME_SEP = /\s+(?:and|vs\.?|versus|with)\s+|\s*[,，、&+]\s*|\s*(?:和|与|跟|及|对比)\s*/i;

/** Two to six short names joined by and / & / , / vs / 和 ("Cha and Luckin coffee", "nvidia, amd & broadcom"), or
 *  null. Each part has at most three words, so a sentence that merely contains "and" ("the impact of tariffs on chips
 *  and memory") is not split. Whether every part really is a company is decided by search (resolveCompareParts). */
export function splitNames(subject: string): string[] | null {
  const s = (subject || '').trim();
  if (!s || s.endsWith('?') || !NAME_SEP.test(s)) return null;
  const parts = s.split(NAME_SEP).map((p) => p.trim()).filter(Boolean);
  if (parts.length < 2 || parts.length > 6) return null;
  if (parts.some((p) => p.split(/\s+/).length > 3)) return null;
  return parts;
}

// Words that make a run of words a sentence, not a list of names ("impact of tariffs on chips").
const SENTENCE_WORDS = new Set(['the', 'of', 'on', 'in', 'for', 'to', 'about', 'from', 'at', 'by', 'a', 'an', 'is',
  'are', 'was', 'were', 'be', 'will', 'would', 'should', 'could', 'can', 'do', 'does', 'did', 'what', 'how', 'why',
  'when', 'which', 'who', 'whose', 'if', 'impact', 'effect', 'news', 'after', 'before', 'since', 'it', 'its', 'this',
  'that', 'these', 'those', 'my', 'me', 'i', 'we', 'you', 'not', 'no', 'than', 'then', 'there', 'their']);

/** Two to six words with no separators that may be a list of names ("Starbucks Chagee luckin", "nvda amd avgo"), or
 *  null. Search segments them into companies (resolveNameList); a word run with sentence words is never a list. */
export function spacedNames(subject: string): string[] | null {
  const s = (subject || '').trim();
  if (!s || /[?？]$/.test(s) || /[一-鿿]/.test(s)) return null;
  const words = s.split(/\s+/).filter(Boolean);
  if (words.length < 2 || words.length > 6) return null;
  if (words.some((w) => SENTENCE_WORDS.has(w.toLowerCase()) || !/^[A-Za-z0-9.\-'’]+$/.test(w))) return null;
  return words;
}

/** For one name inside a comparison ("luckin" among "Starbucks Chagee luckin"): the clear match, or, failing that, a
 *  name that STARTS with it when every such hit is the same company ("luckin" -> Luckin Coffee). Single-name entries
 *  use the stricter confidentMatch, because they may start a paid run. */
export function partMatch<T extends { ticker: string; name?: string | null }>(
  hits: T[], part: string, supported: (h: T) => boolean,
): T | null {
  const exact = confidentMatch(hits, part, supported);
  if (exact) return exact;
  const key = nameKey(part);
  if (key.length < 4) return null;
  const pre = hits.filter((h) => nameKey(h.name || '').startsWith(key));
  if (!pre.length || new Set(pre.map((h) => nameKey(h.name || ''))).size > 1) return null;
  return pre.find(supported) ?? pre[0];
}

/** What to look up, in order: the full text first when only a weak word came off (it may be part of the name). */
export function subjectCandidates(raw: string, intent: SearchIntent): string[] {
  const r = raw.trim();
  if (!intent.strength || intent.subject === r) return [r];
  return intent.strength === 'weak' ? [r, intent.subject] : [intent.subject];
}
