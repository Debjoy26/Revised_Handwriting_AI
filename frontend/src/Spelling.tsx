import React, { useEffect, useState } from 'react';
import * as api from './api';

/**
 * Suggestion-first spelling panel. Never replaces anything without a click.
 * Ignores are session-only; the personal dictionary persists per user.
 */
export function SpellingPanel({ text, textRev, lang, enabled, onReplace, onSelect }: {
  text: string;
  textRev: number;
  lang: string;
  enabled: boolean;
  onReplace: (start: number, end: number, token: string, replacement: string) => void;
  onSelect: (start: number, end: number) => void;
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

  if (!enabled) return null;
  if (!text) return null;
  if (!issues.length) return (
    <div className="review-spelling">
      <span>No spelling issues found</span>
      <button type="button" className="workspace-button workspace-quiet" onClick={() => setTick((t) => t + 1)}>Recheck</button>
    </div>
  );
  const cur = sel !== null ? visible[sel] : null;
  return (
    <section className="review-spelling-panel">
      <div className="review-spelling">
        <h4>Spelling suggestions ({visible.length})</h4>
        <button type="button" className="workspace-button workspace-quiet" onClick={() => setTick((t) => t + 1)}>Recheck</button>
      </div>
      <ul className="review-region-list">
        {visible.map((it: any, i: number) => (
          <li key={i}>
            <button type="button" aria-pressed={i === sel} onClick={() => pick(i)}>
              {it.token}{it.kind === 'UNKNOWN_CAPITALIZED' ? ' (name?)' : ''}
            </button>
          </li>
        ))}
      </ul>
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
