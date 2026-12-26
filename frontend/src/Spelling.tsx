import React, { useEffect, useState } from 'react';
import * as api from './api';

/**
 * Suggestion-first spelling panel. Never replaces anything without a click.
 * Ignores are session-only; the personal dictionary persists per user.
 */
export type RegionLlmSuggestion = { index: number; raw: string; llmText: string };

export function SpellingPanel({ text, textRev, lang, enabled, onReplace, onSelect, llmSuggestions = [], onReplaceRegion }: {
  text: string;
  textRev: number;
  lang: string;
  enabled: boolean;
  onReplace: (start: number, end: number, token: string, replacement: string) => void;
  onSelect: (start: number, end: number) => void;
  llmSuggestions?: RegionLlmSuggestion[];
  onReplaceRegion?: (index: number, text: string) => void;
}) {
  const [issues, setIssues] = useState<any[]>([]);
  const [sel, setSel] = useState<number | null>(null);
  const [sugg, setSugg] = useState<string[] | null>(null);
  const [custom, setCustom] = useState('');
  const [ignoredOnce, setIgnoredOnce] = useState<Set<string>>(new Set());
  const [ignoredAll, setIgnoredAll] = useState<Set<string>>(new Set());
  const [wordsTick, setWordsTick] = useState(0);
  const [tick, setTick] = useState(0);
  const checkId = React.useRef(0);
  const sugId = React.useRef(0);

  useEffect(() => {
    setSel(null);
    setSugg(null);
    if (!enabled || !text) { setIssues([]); return; }
    const id = ++checkId.current;
    const t = setTimeout(async () => {
      try {
        const r = await api.spellingCheck(text, lang);
        if (id === checkId.current) setIssues(r.issues || []);  // drop stale: key changed underneath
      } catch {
        /* spelling never blocks editing */
      }
    }, 400);
    return () => clearTimeout(t);
  }, [text, textRev, lang, enabled, wordsTick, tick]);

  const visible = issues.filter((_, i) => {
    const k = issues[i].token + '@' + i;
    return !ignoredOnce.has(k) && !ignoredAll.has(issues[i].token);
  });

  async function pick(i: number) {
    setSel(i);
    onSelect(visible[i].start, visible[i].end);
    setSugg(null);
    const id = ++sugId.current;
    try {
      const r = await api.spellingSuggest(visible[i].token, lang, 12);
      if (id === sugId.current) setSugg(r.suggestions || []);
    } catch {
      /* leave empty */
    }
  }

  function doReplace(rep: string) {
    if (sel === null) return;
    const it = visible[sel];
    onReplace(it.start, it.end, it.token, rep);
    setSel(null);
  }

  async function addWord(token: string) {
    await api.spellingAddWord(token);
    setWordsTick((t) => t + 1);
    setSel(null);
  }

  if (!enabled && llmSuggestions.length === 0) return null;
  const llmBlock = llmSuggestions.length > 0 && onReplaceRegion && (
    <div className="review-inset" aria-label="LLM context suggestions by region">
      <h4>LLM context suggestions ({llmSuggestions.length})</h4>
      <ul className="review-region-spelling">
        {llmSuggestions.map((s) => (
          <li key={s.index}>
            <p className="review-word-line"><b>Region {s.index + 1}</b> · LLM context</p>
            <p className="review-word-skip">OCR: {s.raw || '(empty)'}</p>
            <p><b>{s.llmText}</b></p>
            <div className="workspace-actions">
              <button type="button" className="workspace-button workspace-primary"
                onClick={() => onReplaceRegion(s.index, s.llmText)}>
                Replace region {s.index + 1} in transcript
              </button>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
  if (!enabled || !text) return llmBlock || null;
  const cur = sel !== null && sel < visible.length ? visible[sel] : null;
  return (
    <section className="review-spelling-panel">
      <div className="review-spelling">
        <h4>Spelling suggestions ({visible.length})</h4>
        <button type="button" className="workspace-button workspace-quiet" onClick={() => setTick((t) => t + 1)}>Recheck</button>
      </div>
      {issues.length === 0 && <p>No spelling issues found</p>}
      {issues.length > 0 && (
      <ul className="review-region-list">
        {visible.map((it: any, i: number) => (
          <li key={i}>
            <button type="button" aria-pressed={i === sel} onClick={() => pick(i)}>
              {it.token}{it.kind === 'UNKNOWN_CAPITALIZED' ? ' (name?)' : ''}
            </button>
          </li>
        ))}
      </ul>
      )}
      {cur && (
        <div className="review-inset">
          <p>Suggestions for <b>{cur.token}</b>{sugg === null ? '…' : ''}</p>
          <div className="workspace-actions">
            {(sugg || []).map((s) => <button type="button" key={s} onClick={() => doReplace(s)}>{s}</button>)}
          </div>
          {sugg !== null && sugg.length === 0 && (
            <p>No close matches. Check word spacing, or add the word to your dictionary if it is correct.</p>
          )}
          <div className="workspace-actions review-custom-word">
            <input type="text" aria-label="Custom replacement" placeholder="Custom replacement" value={custom} onChange={(e) => setCustom(e.target.value)} />
            <button type="button" disabled={!custom} onClick={() => { doReplace(custom); setCustom(''); }}>Replace</button>
          </div>
          <div className="workspace-actions">
            <button type="button" onClick={() => { setIgnoredOnce(new Set(ignoredOnce).add(cur.token + '@' + sel)); setSel(null); }}>Ignore once</button>
            <button type="button" onClick={() => { setIgnoredAll(new Set(ignoredAll).add(cur.token)); setSel(null); }}>Ignore all</button>
            <button type="button" onClick={() => { setIgnoredOnce(new Set()); setIgnoredAll(new Set()); }}>Reset ignored</button>
            <button type="button" onClick={() => addWord(cur.token)}>Add to dictionary</button>
          </div>
        </div>
      )}
      {llmBlock}
    </section>
  );
}

type RegionWord = {
  start: number;
  end: number;
  token: string;
  status: 'known' | 'unknown' | 'skipped';
  suggestions: string[];
};

type WordSub = { word: string; src: 'LLM' | 'TrOCR' };

/** Same token spans as backend spelling.textscan._tokenize, so words[k] from
 * /api/spelling/region/ maps 1:1 to token index k (and by UTF-16 start offset). */
export function tokenizeSpans(text: string): Array<{ start: number; end: number; token: string }> {
  const isAlnum = (c: string) => /[\p{L}\p{N}]/u.test(c);
  const isWord = (c: string) => /[\p{L}\p{N}\p{M}]/u.test(c);
  const out: Array<{ start: number; end: number; token: string }> = [];
  const n = text.length;
  let i = 0;
  while (i < n) {
    if (!isAlnum(text[i])) { i++; continue; }
    const s = i;
    i++;
    while (i < n && isWord(text[i])) i++;
    while (i < n && (text[i] === "'" || text[i] === '\u2019' || text[i] === '-' || text[i] === '\u2010' || text[i] === '\u2011')
      && i + 1 < n && isAlnum(text[i + 1])) {
      i++;
      while (i < n && isWord(text[i])) i++;
    }
    out.push({ start: s, end: i, token: text.slice(s, i) });
  }
  return out;
}

function tokenizeWords(text: string): string[] {
  return tokenizeSpans(text).map((t) => t.token);
}

function _normWord(w: string): string {
  return w.toLowerCase().replace(/[^a-z0-9']/g, '');
}

/** Word-level LCS alignment between the raw region text and one re-read
 * opinion; positions the opinion changed become per-word suggestion entries.
 * Suggestions only — nothing is auto-replaced. */
export function alignSubstitutions(rawText: string, corrected: string, src: 'LLM' | 'TrOCR',
  into: Record<number, WordSub[]>) {
  const a = tokenizeWords(rawText);
  const b = tokenizeWords(corrected);
  const n = a.length, m = b.length;
  if (!n || !m) return;
  const dp: number[][] = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--)
    for (let j = m - 1; j >= 0; j--)
      dp[i][j] = _normWord(a[i]) === _normWord(b[j]) ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
  const push = (idx: number, w: string) => {
    if (idx < 0 || _normWord(w) === _normWord(a[idx])) return;
    const list = (into[idx] = into[idx] || []);
    if (list.some((s) => _normWord(s.word) === _normWord(w))) return;
    list.push({ word: w, src });
  };
  let i = 0, j = 0;
  while (i < n && j < m) {
    if (_normWord(a[i]) === _normWord(b[j])) { i++; j++; }
    else if (i + 1 < n && j + 1 < m && _normWord(a[i + 1]) === _normWord(b[j + 1])) { push(i, b[j]); i++; j++; }
    else if (dp[i + 1][j] >= dp[i][j + 1]) { i++; }
    else { push(i, b[j]); j++; }
  }
  while (j < m) { push(n - 1, b[j]); j++; }
}

/** Region spelling (Option B): lists EVERY word. Unknown → corrections;
 *  known → alternates (catches real-word OCR errors); corrections are
 *  previewed only — raw OCR text is never rewritten. When the LLM/TrOCR
 *  lanes produced a re-read, changed words surface as top suggestions. */
export function RegionSpelling({ text, lang, enabled, llmText, htrText, onCopy, onInsert }: {
  text: string;
  lang: string;
  enabled: boolean;
  llmText?: string;
  htrText?: string;
  onCopy: (text: string) => void;
  onInsert: (text: string) => void;
}) {
  const [words, setWords] = useState<RegionWord[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [showOnlyIssues, setShowOnlyIssues] = useState(false);
  const [replacements, setReplacements] = useState<Record<number, string>>({});
  const [custom, setCustom] = useState<Record<number, string>>({});
  const requestId = React.useRef(0);

  const subs = React.useMemo(() => {
    const map: Record<number, WordSub[]> = {};
    if (llmText) alignSubstitutions(text, llmText, 'LLM', map);
    if (htrText) alignSubstitutions(text, htrText, 'TrOCR', map);
    return map;
  }, [text, llmText, htrText]);

  useEffect(() => {
    const id = ++requestId.current;
    setWords([]);
    setReplacements({});
    setCustom({});
    setError('');
    if (!enabled || !text) { setLoading(false); return; }
    setLoading(true);
    api.spellingRegionCheck(text, lang, 8).then((r) => {
      if (id === requestId.current) setWords(r.words || []);
    }).catch(() => {
      if (id === requestId.current) setError('Region spelling is unavailable. The OCR result is unchanged.');
    }).finally(() => {
      if (id === requestId.current) setLoading(false);
    });
  }, [text, lang, enabled]);

  // Base token list: API words when loaded, local token spans otherwise (so LLM
  // context suggestions are visible immediately and even if spelling is off).
  const rows: RegionWord[] = words.length > 0 ? words : tokenizeSpans(text).map((t) => ({
    start: t.start, end: t.end, token: t.token, status: 'skipped', suggestions: [],
  }));
  // Map each row to its token index in tokenizeSpans(text) via UTF-16 start offset
  // (exact even for hyphens/apostrophes, never confused by repeated words).
  const rawIndexOf = React.useMemo(() => {
    const byStart = new Map<number, number>();
    tokenizeSpans(text).forEach((t, idx) => { if (!byStart.has(t.start)) byStart.set(t.start, idx); });
    return rows.map((w, k) => byStart.get(w.start) ?? k);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text, rows]);

  const corrected = React.useMemo(() => {
    let cursor = 0;
    let out = '';
    for (let i = 0; i < rows.length; i++) {
      const w = rows[i];
      const replacement = replacements[i];
      if (replacement === undefined || text.slice(w.start, w.end) !== w.token) continue;
      out += text.slice(cursor, w.start) + replacement;
      cursor = w.end;
    }
    return out + text.slice(cursor);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text, rows, replacements]);
  const hasCorrections = Object.keys(replacements).length > 0;
  const unknownCount = rows.filter((w) => w.status === 'unknown').length;
  const llmCount = Object.keys(subs).filter((k) => (subs[Number(k)] || []).length > 0).length;
  const visible = showOnlyIssues
    ? rows.filter((w, k) => w.status === 'unknown' || (subs[rawIndexOf[k]] || []).length > 0)
    : rows;

  if (!text) return null;
  return (
    <section className="review-inset" aria-label="Region spelling suggestions">
      <div className="review-spelling">
        <h4>Region spelling ({unknownCount} flagged{llmCount ? ` · ${llmCount} LLM` : ''})</h4>
        <button type="button" className="workspace-button workspace-quiet"
          aria-pressed={showOnlyIssues} onClick={() => setShowOnlyIssues((v) => !v)}>
          {showOnlyIssues ? 'Show all words' : 'Show only issues'}
        </button>
      </div>
      {loading && <p role="status">Checking every word…</p>}
      {error && <p className="workspace-alert is-error" role="alert">{error}</p>}
      {!loading && !error && rows.length === 0 && <p>No words to check in this region.</p>}
      {!error && visible.length > 0 && (
        <ul className="review-region-spelling">
          {visible.map((w) => {
            const i = rows.indexOf(w);
            const rawIdx = rawIndexOf[i];
            const subsFor = rawIdx !== undefined ? (subs[rawIdx] || []) : [];
            const showSugg = w.status !== 'skipped' || subsFor.length > 0;
            return (
              <li key={`${i}-${w.start}`} data-status={w.status}>
                <p className="review-word-line">
                  {w.status === 'known' && <><span className="review-word-ok" aria-label="spelled correctly">✓</span> {w.token}</>}
                  {w.status === 'unknown' && <b>{w.token}</b>}
                  {w.status === 'skipped' && <span className="review-word-skip">{w.token}</span>}
                  {subsFor.some((s) => s.src === 'LLM') && <span className="review-word-skip"> · LLM suggests a change</span>}
                </p>
                {showSugg && (
                  <>
                    <div className="workspace-actions">
                      {subsFor.map((s) => (
                        <button type="button" className="workspace-button" key={`${s.src}-${s.word}`}
                          aria-pressed={replacements[i] === s.word}
                          onClick={() => setReplacements((current) => ({ ...current, [i]: s.word }))}>
                          {s.word} · {s.src}
                        </button>
                      ))}
                      {w.suggestions.map((suggestion) => (
                        <button type="button" className="workspace-button workspace-quiet" key={suggestion}
                          aria-pressed={replacements[i] === suggestion}
                          onClick={() => setReplacements((current) => ({ ...current, [i]: suggestion }))}>
                          {suggestion}
                        </button>
                      ))}
                      {w.suggestions.length === 0 && subsFor.length === 0 && <span className="review-word-skip">no alternates</span>}
                    </div>
                    <div className="workspace-actions review-custom-word">
                      <input type="text" aria-label={`Custom replacement for ${w.token}`}
                        placeholder="Custom replacement" value={custom[i] || ''}
                        onChange={(e) => setCustom((current) => ({ ...current, [i]: e.target.value }))} />
                      <button type="button" disabled={!(custom[i] || '').trim()}
                        onClick={() => setReplacements((current) => ({ ...current, [i]: custom[i].trim() }))}>
                        Use custom
                      </button>
                      {replacements[i] !== undefined && (
                        <button type="button" className="workspace-button workspace-quiet"
                          onClick={() => setReplacements((current) => {
                            const next = { ...current };
                            delete next[i];
                            return next;
                          })}>
                          Reset
                        </button>
                      )}
                    </div>
                  </>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {hasCorrections && (
        <div className="review-inset">
          <h5>Corrected region preview</h5>
          <pre className="review-text">{corrected}</pre>
          <div className="workspace-actions">
            <button type="button" className="workspace-button" onClick={() => onCopy(corrected)}>Copy corrected region</button>
            <button type="button" className="workspace-button" onClick={() => onInsert(corrected)}>Replace this region in transcript</button>
            <button type="button" className="workspace-button workspace-quiet" onClick={() => setReplacements({})}>Reset corrections</button>
          </div>
        </div>
      )}
    </section>
  );
}


export function SpellingPrefs({ lang, enabled, onChange }: { lang: string; enabled: boolean; onChange: () => void }) {
  const [words, setWords] = useState<string[]>([]);
  async function refresh() {
    try {
      const r = await api.spellingWords();
      setWords(r.words);
    } catch {
      /* ignore */
    }
  }
  useEffect(() => { refresh(); }, []);
  return (
    <details className="review-extra">
      <summary>Spelling settings</summary>
      <div className="workspace-actions review-spelling-options">
        <label className="workspace-checkbox">
          <input type="checkbox" checked={enabled} onChange={async (e) => { await api.patchMe({ spelling_enabled: e.target.checked }); onChange(); }} />
          Spelling assistance
        </label>
        <label>Language{' '}
          <select value={lang} onChange={async (e) => { await api.patchMe({ spelling_lang: e.target.value }); onChange(); }}>
            <option value="en-US">English (US)</option>
            <option value="en-GB">English (UK)</option>
            <option value="en-CA">English (Canada)</option>
          </select>
        </label>
      </div>
      <h4>Personal dictionary ({words.length})</h4>
      {words.length > 0 ? (
        <ul className="review-region-list">
          {words.map((w) => (
            <li key={w}>{w} <button type="button" aria-label={`Remove ${w} from your dictionary`}
              onClick={async () => { await api.spellingRemoveWord(w); refresh(); onChange(); }}>Remove</button></li>
          ))}
        </ul>
      ) : <p>No words added yet.</p>}
    </details>
  );
}
