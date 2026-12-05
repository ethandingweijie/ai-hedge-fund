/**
 * Voice input for the landing search (owner, 2026-12-05): speak a ticker, a company, a comparison or a question.
 *
 * Uses the browser's own speech recognition (Web Speech API: Chrome, Edge, Safari incl. iOS). No audio leaves the
 * browser through us -- the browser's recogniser handles it -- and nothing is stored. Where the API is missing the
 * mic button is not shown.
 */
import { useCallback, useEffect, useRef, useState } from 'react';

type Rec = {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  maxAlternatives: number;
  onresult: ((e: any) => void) | null;
  onerror: ((e: any) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
};

function recogniserCtor(): (new () => Rec) | null {
  if (typeof window === 'undefined') return null;
  const w = window as any;
  return w.SpeechRecognition || w.webkitSpeechRecognition || null;
}

export function speechSupported(): boolean {
  return recogniserCtor() !== null;
}

export type SpeechError = 'denied' | 'no-speech' | 'failed' | null;

/** onText(text, final) is called as words arrive (interim) and once more with the final text. */
export function useSpeech(onText: (text: string, final: boolean) => void, lang: string) {
  const [listening, setListening] = useState(false);
  const [error, setError] = useState<SpeechError>(null);
  const recRef = useRef<Rec | null>(null);
  const cbRef = useRef(onText);
  cbRef.current = onText;

  useEffect(() => () => { try { recRef.current?.abort(); } catch { /* already stopped */ } }, []);

  const stop = useCallback(() => {
    try { recRef.current?.stop(); } catch { /* already stopped */ }
  }, []);

  const start = useCallback(() => {
    const Ctor = recogniserCtor();
    if (!Ctor) return;
    try { recRef.current?.abort(); } catch { /* none running */ }
    const rec = new Ctor();
    rec.lang = lang;
    rec.interimResults = true;
    rec.continuous = false;          // one utterance, then it stops by itself
    rec.maxAlternatives = 1;
    rec.onresult = (e: any) => {
      let text = '';
      let final = false;
      for (let i = 0; i < e.results.length; i++) {
        text += e.results[i][0]?.transcript ?? '';
        if (e.results[i].isFinal) final = true;
      }
      // Speech engines add a closing full stop; the box routes on words, so drop it ("Analyse Tencent.").
      cbRef.current(text.trim().replace(/[.。]+$/, ''), final);
    };
    rec.onerror = (e: any) => {
      const code = String(e?.error || '');
      setError(code === 'not-allowed' || code === 'service-not-allowed' ? 'denied'
        : code === 'no-speech' ? 'no-speech' : code === 'aborted' ? null : 'failed');
    };
    rec.onend = () => { setListening(false); recRef.current = null; };
    recRef.current = rec;
    setError(null);
    try {
      rec.start();
      setListening(true);
    } catch {
      setListening(false);
      setError('failed');
    }
  }, [lang]);

  return { supported: speechSupported(), listening, error, start, stop };
}
