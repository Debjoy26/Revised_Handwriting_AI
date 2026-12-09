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
  if (!text) return <p style={{ color: '#595959' }}>Nothing to check yet — extract a page or type in the editor above.</p>;
  if (!issues.length) return <p style={{ color: '#595959' }}>Spelling: no issues. <button onClick={() => setTick((t) => t + 1)}>Recheck</button></p>;
  const cur = sel !== null ? visible[sel] : null;
  return (
    <div style={{ borderTop: '1px solid #ddd', marginTop: 8, paddingTop: 8 }}>
      <p><b>Spelling ({visible.length}):</b> <button onClick={() => setTick((t) => t + 1)}>Recheck</button></p>
      <ul>
        {visible.map((it: any, i: number) => (
          <li key={i}>
            <button onClick={() => pick(i)} style={{ fontWeight: i === sel ? 'bold' : undefined }}>
              {it.token}
            </button>{' '}
            <span style={{ color: '#595959' }}>{it.kind === 'UNKNOWN_CAPITALIZED' ? 'name?' : 'unknown'}</span>
          </li>
        ))}
      </ul>
      {cur && (
        <div style={{ background: '#fafafa', padding: 8 }}>
          <p>Suggestions for <b>{cur.token}</b>:{sugg === null ? ' …' : ''}</p>
          {(sugg || []).map((s) => (
            <span key={s}><button onClick={() => doReplace(s)}>{s}</button>{' '}</span>
          ))}
          {sugg !== null && sugg.length === 0 && (
            <p style={{ color: '#595959' }}>No close matches — check word spacing (e.g. missing spaces), or add it to your dictionary if it is correct.</p>
          )}
          <div>
            <input placeholder="custom replacement" value={custom} onChange={(e) => setCustom(e.target.value)} />
            {' '}<button onClick={() => { if (custom) { doReplace(custom); setCustom(''); } }}>Replace with custom</button>
          </div>
              <div style={{ marginTop: 4 }}>
                <button onClick={() => { setIgnoredOnce(new Set(ignoredOnce).add(cur.token + '@' + sel)); setSel(null); }}>Ignore once</button>
                {' '}<button onClick={() => { setIgnoredAll(new Set(ignoredAll).add(cur.token)); setSel(null); }}>Ignore all</button>
                {' '}<button onClick={() => { setIgnoredOnce(new Set()); setIgnoredAll(new Set()); }}>Reset ignored</button>
                {' '}<button onClick={() => addWord(cur.token)}>Add to dictionary</button>
              </div>
        </div>
      )}
    </div>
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
    <div style={{ border: '1px dashed #bbb', padding: 8, marginTop: 8 }}>
      <label><input type="checkbox" checked={enabled} onChange={async (e) => { await api.patchMe({ spelling_enabled: e.target.checked }); onChange(); }} /> Spelling assistance</label>
      {' '}Language <select value={lang} onChange={async (e) => { await api.patchMe({ spelling_lang: e.target.value }); onChange(); }}>
        <option value="en-US">en-US</option>
        <option value="en-GB">en-GB</option>
        <option value="en-CA">en-CA</option>
      </select>
      <p>Personal dictionary ({words.length}):</p>
      <ul>
        {words.map((w) => (
          <li key={w}>{w} <button onClick={async () => { await api.spellingRemoveWord(w); refresh(); onChange(); }}>Remove</button></li>
        ))}
      </ul>
      {words.length === 0 && <p>—</p>}
    </div>
  );
}
