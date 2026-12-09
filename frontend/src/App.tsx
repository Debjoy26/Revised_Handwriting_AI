import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import './auth.css';
import * as api from './api';
import { NotFound, Privacy, Terms } from './Legal';
import { SpellingPanel, SpellingPrefs } from './Spelling';
import { EvalPanel } from './Eval';
import { MIN_SCORE, StrengthMeter, strengthScore } from './Strength';

type View = { name: 'auth' } | { name: 'list' } | { name: 'detail'; id: string } | { name: 'forgot' } | { name: 'reset'; uid: string; token: string } | { name: 'verify'; uid: string; token: string } | { name: 'privacy' } | { name: 'terms' } | { name: 'notfound' };

function parseHash(): View | null {
  const h = window.location.hash;
  if (h === '#/privacy') return { name: 'privacy' };
  if (h === '#/terms') return { name: 'terms' };
  for (const [prefix, name] of [['#/reset', 'reset'], ['#/verify', 'verify']] as const) {
    if (h.startsWith(prefix)) {
      const q = new URLSearchParams(h.slice(prefix.length));
      if (q.get('uid') && q.get('token')) return { name, uid: q.get('uid')!, token: q.get('token')! } as View;
      return { name: 'notfound' };
    }
  }
  if (h === '#/forgot') return { name: 'forgot' };
  if (h && h !== '#' && h !== '#/') return { name: 'notfound' };
  return null;
}

function PasswordField({ value, onChange, auto, placeholder, meter, required }: {
  value: string; onChange: (v: string) => void; auto: string; placeholder: string; meter?: boolean; required?: boolean;
}) {
  const [show, setShow] = useState(false);
  return (
    <div className="auth-field">
      <div className="auth-row">
        <input placeholder={placeholder} type={show ? 'text' : 'password'} autoComplete={auto} required={required}
          value={value} onChange={(ev) => onChange(ev.target.value)} />
        <button type="button" className="auth-mini" onClick={() => setShow(!show)}>{show ? 'Hide' : 'Show'}</button>
      </div>
      {meter && <StrengthMeter password={value} />}
    </div>
  );
}

function Auth({ onDone }: { onDone: () => void }) {
  const [mode, setMode] = useState<'login' | 'signup'>('login');
  const [u, setU] = useState('');
  const [e, setE] = useState('');
  const [p, setP] = useState('');
  const [remember, setRemember] = useState(true);
  const [agree, setAgree] = useState(false);
  const [err, setErr] = useState('');
  const [pending, setPending] = useState(false);
  const [unverified, setUnverified] = useState(false);
  async function suggest() {
    try {
      const r = await api.suggestPassphrase();
      setP(r.passphrase);
    } catch (e: any) {
      setErr(e.message);
    }
  }
  async function submit(ev: React.FormEvent) {
    ev.preventDefault();
    setErr('');
    setUnverified(false);
    if (mode === 'signup' && !agree) {
      setErr('Please accept the Privacy Policy and Terms to create an account.');
      return;
    }
    try {
      if (mode === 'login') {
        await api.login(u, p, remember);
        onDone();
      } else {
        await api.signup(u, e, p, true);
        setPending(true);  // account exists but inactive: verify via the email link
      }
    } catch (e: any) {
      if (String(e.message).includes('403')) setUnverified(true);
      setErr(e.message + (mode === 'signup' ? ' (needs a Good-strength password + an email)' : ''));
    }
  }
  async function resend() {
    setErr('');
    try {
      await api.resendVerification(e);
      setErr('Verification email re-sent — check your inbox (and spam).');
    } catch (e: any) {
      setErr(e.message);
    }
  }
  if (pending && mode === 'signup') {
    return (
      <div className="auth-page">
        <div className="auth-card">
          <div className="auth-brand"><div className="panda" aria-hidden="true">📬</div><h1>Check your inbox</h1></div>
          <p className="auth-ok">Account created for <b>{u}</b>. Click the verification link we sent to <b>{e}</b> to activate it, then log in.</p>
          <button className="auth-btn secondary" onClick={() => { setPending(false); setMode('login'); }}>Back to log in</button>
        </div>
      </div>
    );
  }
  return (
    <div className="auth-page">
      <div className="auth-card">
        <div className="auth-brand">
          <div className="panda" aria-hidden="true">🐼</div>
          <h1>Handwriting AI</h1>
          <p>Offline-grade OCR, now on the web. Raw stays read-only — you keep the edit.</p>
        </div>
        <div className="auth-tabs">
          <button className={mode === 'login' ? 'active' : ''} onClick={() => { setMode('login'); setErr(''); }}>Log in</button>
          <button className={mode === 'signup' ? 'active' : ''} onClick={() => { setMode('signup'); setErr(''); }}>Sign up</button>
        </div>
        <form onSubmit={submit}>
          <div className="auth-field">
            <input placeholder="username" autoComplete="username" required value={u} onChange={(ev) => setU(ev.target.value)} />
          </div>
          {mode === 'signup' && (
            <div className="auth-field">
              <input placeholder="email" type="email" autoComplete="email" required value={e} onChange={(ev) => setE(ev.target.value)} />
            </div>
          )}
          <PasswordField value={p} onChange={setP} auto={mode === 'login' ? 'current-password' : 'new-password'} placeholder="password" meter={mode === 'signup'} required />
          {mode === 'signup' && <button type="button" className="auth-link" onClick={suggest}>Suggest a strong one for me ✨</button>}
          {mode === 'signup' && (
            <label className="auth-check">
              <input type="checkbox" checked={agree} onChange={(ev) => setAgree(ev.target.checked)} />
              <span>I agree to the <a href="#/privacy" target="_blank" rel="noopener">Privacy Policy</a> and <a href="#/terms" target="_blank" rel="noopener">Terms</a></span>
            </label>
          )}
          {mode === 'login' && (
            <label className="auth-check">
              <input type="checkbox" checked={remember} onChange={(ev) => setRemember(ev.target.checked)} /> Keep me signed in
            </label>
          )}
          <button className="auth-btn" type="submit" disabled={mode === 'signup' && (strengthScore(p) < MIN_SCORE || !agree)}>
            {mode === 'login' ? 'Log in →' : 'Create account'}
          </button>
        </form>
        <div className="auth-meta">
          <span />
          {mode === 'login' && <button className="auth-link" onClick={() => { window.location.hash = '#/forgot'; }}>Forgot password?</button>}
        </div>
        {err && <p className="auth-error">{err}</p>}
        {unverified && mode === 'login' && (
          <p>Didn't get the email? <button className="auth-link" onClick={resend}>Re-send verification link</button></p>
        )}
      </div>
    </div>
  );
}

function Forgot({ onBack }: { onBack: () => void }) {
  const [email, setEmail] = useState('');
  const [done, setDone] = useState(false);
  const [err, setErr] = useState('');
  async function submit(ev: React.FormEvent) {
    ev.preventDefault();
    try {
      await api.requestReset(email);
      setDone(true);
    } catch (e: any) {
      setErr(e.message);
    }
  }
  if (done) return (
    <div className="auth-page">
      <div className="auth-card">
        <div className="auth-brand"><div className="panda" aria-hidden="true">📬</div><h1>Check your inbox</h1></div>
        <p className="auth-ok">If that email is registered, a reset link is on its way. Check your inbox (and spam).</p>
        <button className="auth-btn secondary" onClick={onBack}>Back to log in</button>
      </div>
    </div>
  );
  return (
    <div className="auth-page">
      <div className="auth-card">
        <div className="auth-brand"><div className="panda" aria-hidden="true">🔑</div><h1>Reset password</h1><p>We’ll email you a one-time sign-in link.</p></div>
        <form onSubmit={submit}>
          <div className="auth-field">
            <input placeholder="account email" type="email" autoComplete="email" required value={email} onChange={(ev) => setEmail(ev.target.value)} />
          </div>
          <button className="auth-btn" type="submit">Send reset link</button>
        </form>
        <div className="auth-meta"><span /><button className="auth-link" onClick={onBack}>Back to log in</button></div>
        {err && <p className="auth-error">{err}</p>}
      </div>
    </div>
  );
}

function Reset({ uid, token, onDone }: { uid: string; token: string; onDone: () => void }) {
  const [p1, setP1] = useState('');
  const [err, setErr] = useState('');
  async function submit(ev: React.FormEvent) {
    ev.preventDefault();
    try {
      await api.confirmReset(uid, token, p1);
      window.location.hash = '';
      onDone();
    } catch (e: any) {
      setErr(e.message);
    }
  }
  return (
    <div className="auth-page">
      <div className="auth-card">
        <div className="auth-brand"><div className="panda" aria-hidden="true">🔑</div><h1>Choose a new password</h1><p>This link works once — pick something strong.</p></div>
        <form onSubmit={submit}>
          <PasswordField value={p1} onChange={setP1} auto="new-password" placeholder="new password" meter required />
          <button className="auth-btn" type="submit" disabled={strengthScore(p1) < MIN_SCORE}>Set password</button>
        </form>
        {err && <p className="auth-error">{err}</p>}
      </div>
    </div>
  );
}

function Verify({ uid, token, onDone }: { uid: string; token: string; onDone: () => void }) {
  const [state, setState] = useState<'working' | 'ok' | 'bad'>('working');
  useEffect(() => {
    api.verifyEmail(uid, token).then(() => setState('ok')).catch(() => setState('bad'));
  }, []);
  return (
    <div className="auth-page">
      <div className="auth-card">
        <div className="auth-brand"><div className="panda" aria-hidden="true">✉️</div><h1>Email verification</h1></div>
        {state === 'working' && <p>Verifying…</p>}
        {state === 'ok' && (<><p className="auth-ok">Email verified — your account is active.</p><button className="auth-btn" onClick={() => { window.location.hash = ''; onDone(); }}>Log in</button></>)}
        {state === 'bad' && (<><p className="auth-error">This link is invalid or expired.</p><button className="auth-btn secondary" onClick={() => { window.location.hash = ''; onDone(); }}>Back</button></>)}
      </div>
    </div>
  );
}

function List({ onOpen }: { onOpen: (id: string) => void }) {
  const [docs, setDocs] = useState<any[]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [notice, setNotice] = useState('');
  async function refresh() {
    try {
      const d = await api.listDocuments();
      setDocs(Array.isArray(d) ? d : d.results || []);
    } catch (e: any) {
      setErr(e.message);
    }
  }
  useEffect(() => { refresh(); }, []);
  async function upload(files: FileList | null) {
    if (!files || !files.length) return;
    setBusy(true);
    setNotice('');
    try {
      const { id, skipped } = await api.uploadDocument(Array.from(files));
      if (skipped && skipped.length) {
        setNotice('Skipped: ' + skipped.map((s) => `${s.name} (${s.reason})`).join('; '));
      }
      onOpen(id);
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  }
  async function remove(id: string) {
    if (!confirm('Delete this document and its pages?')) return;
    await api.deleteDocument(id);
    refresh();
  }
  return (
    <div>
      <h2>Documents</h2>
      <input type="file" multiple accept=".pdf,.jpg,.jpeg,.png" disabled={busy} onChange={(e) => upload(e.target.files)} />
      {notice && <p style={{ color: '#7a4a00' }}>{notice}</p>}
      {err && <p style={{ color: 'red' }}>{err}</p>}
      <ul>
        {docs.map((d) => (
          <li key={d.id}>
            <button onClick={() => onOpen(d.id)}>{d.filename}</button> [{d.kind}] {d.status}
            {' '}<button onClick={() => remove(d.id)}>Delete</button>
          </li>
        ))}
      </ul>
    </div>
  );
}

function PageCard({ page, docId, onPrep, onPages, onDirty, spellLang, spellOn }: { page: any; docId: string; onPrep: () => void; onPages: () => void; onDirty: (id: string, dirty: boolean) => void; spellLang: string; spellOn: boolean }) {
  const [text, setText] = useState(page.edited_text || '');
  const [textRev, setTextRev] = useState(0);
  const [saved, setSaved] = useState(false);
  const [err, setErr] = useState('');
  const [rev, setRev] = useState(0);
  const [fine, setFine] = useState(0);
  const [cropMode, setCropMode] = useState(false);
  const [drag, setDrag] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null);
  const [selIdx, setSelIdx] = useState<number | null>(null);
  const [selResult, setSelResult] = useState<any>(null);
  const [nat, setNat] = useState({ w: 0, h: 0 });
  const imgRef = React.useRef<HTMLImageElement>(null);
  const areaRef = React.useRef<HTMLTextAreaElement>(null);
  const prep = page.prep || {};
  const regions: any[] = page.regions || [];
  useEffect(() => { setText(page.edited_text || ''); setSaved(false); setSelIdx(null); setSelResult(null); onDirty(page.id, false); }, [page.id]);
  useEffect(() => { setFine(Number(prep.fineDegrees || 0)); setRev((r) => r + 1); }, [JSON.stringify(prep)]);
  function markDirty(v: string) { setText(v); setSaved(false); onDirty(page.id, true); }
  async function save() {
    setErr('');
    try {
      await api.updatePage(page.id, text);
      setSaved(true);
      setTextRev((r) => r + 1);
      onDirty(page.id, false);
      onPages(); // refresh the document so Combined/Export see the saved text
    } catch (e: any) {
      setErr(e.message);
    }
  }
  async function restoreRaw() {
    if (!confirm('Restore Raw? This replaces your edited text with the raw OCR output.')) return;
    setErr('');
    try {
      const p = await api.restorePage(page.id);
      setText(p.edited_text || '');
      setSaved(true);
      setTextRev((r) => r + 1);
      onDirty(page.id, false);
      onPages(); // refresh the document so Combined/Export see the restored text
    } catch (e: any) {
      setErr(e.message);
    }
  }
  async function reextract() {
    setErr('');
    try {
      await api.reextractPage(page.id);
      setSelIdx(null);
      onPrep();
    } catch (e: any) {
      if (!String(e.message).includes('409')) setErr(e.message);
    }
  }
  async function copyText(t: string) {
    try {
      await navigator.clipboard.writeText(t);
    } catch (e: any) {
      setErr('copy failed: ' + e.message);
    }
  }
  function safeReplace(start: number, end: number, token: string, rep: string) {
    // Client-side SafeReplace: range must hold exactly the flagged token.
    if (text.slice(start, end) !== token) return;
    markDirty(text.slice(0, start) + rep + text.slice(end));
    setTextRev((r) => r + 1);
    setSelIdx(null);
  }
  function selectRange(start: number, end: number) {
    const el = areaRef.current;
    if (!el) return;
    el.focus();
    el.selectionStart = start;
    el.selectionEnd = end;
  }
  function insertAtCaret(t: string) {
    const el = areaRef.current;
    if (!el) { markDirty(text + t); return; }
    const s = el.selectionStart || 0, e = el.selectionEnd || 0;
    markDirty(text.slice(0, s) + t + text.slice(e));
    requestAnimationFrame(() => { el.focus(); el.selectionStart = el.selectionEnd = s + t.length; });
  }
  async function turn(dir: 1 | 3) {
    setErr('');
    try {
      const cur = Number(prep.quarterTurnsCw || 0);
      await api.updatePrep(page.id, { quarterTurnsCw: (cur + dir) % 4, fineDegrees: Number(prep.fineDegrees || 0) });
      setSelIdx(null);
      onPrep();
    } catch (e: any) {
      if (!String(e.message).includes('409')) setErr(e.message);
    }
  }
  async function applyStraighten() {
    setErr('');
    try {
      await api.updatePrep(page.id, { fineDegrees: fine });
      setSelIdx(null);
      onPrep();
    } catch (e: any) {
      if (!String(e.message).includes('409')) setErr(e.message);
    }
  }
  async function reset() {
    setErr('');
    try {
      await api.updatePrep(page.id, { reset: true });
      setFine(0);
      setSelIdx(null);
      onPrep();
    } catch (e: any) {
      if (!String(e.message).includes('409')) setErr(e.message);
    }
  }
  function pos(clientX: number, clientY: number) {
    const img = imgRef.current!;
    const r = img.getBoundingClientRect();
    const sx = img.naturalWidth / r.width;
    const sy = img.naturalHeight / r.height;
    return { x: Math.round((clientX - r.left) * sx), y: Math.round((clientY - r.top) * sy) };
  }
  // Pointer events unify mouse + touch and, with capture, keep firing even
  // when the pointer leaves the image mid-drag. Native image ghost-dragging
  // is disabled (draggable={false} + onDragStart) so it can't steal the gesture.
  function dragRect() {
    if (!drag) return null;
    const x0 = Math.min(drag.x0, drag.x1), y0 = Math.min(drag.y0, drag.y1);
    const x1 = Math.max(drag.x0, drag.x1), y1 = Math.max(drag.y0, drag.y1);
    if (x1 - x0 < 8 || y1 - y0 < 8) return null;
    return [x0, y0, x1, y1];
  }
  async function applyCrop() {
    const r = dragRect();
    if (!r) { setErr('drag a larger rectangle'); return; }
    setErr('');
    try {
      await api.updatePrep(page.id, { crop: r });
      setDrag(null);
      setCropMode(false);
      setSelIdx(null);
      onPrep();
    } catch (e: any) {
      if (!String(e.message).includes('409')) setErr(e.message);
    }
  }
  async function recognize(kind: 'selection' | 'line') {
    const r = dragRect();
    if (!r) { setErr('drag a rectangle on the image first (Crop mode)'); return; }
    setErr('');
    setSelResult(null);
    try {
      const t0 = performance.now();
      const out = await api.recognizeRect(page.id, kind, r);
      setSelResult({ kind, ...out, ms: Math.round(performance.now() - t0) });
    } catch (e: any) {
      setErr(e.message);
    }
  }
  async function moveDir(dir: 'up' | 'down') {
    setErr('');
    try {
      await api.movePage(docId, page.id, dir);
    } catch (e: any) {
      setErr(e.message);
      return;
    }
    onPages();
  }
  async function removePage() {
    if (!confirm('Remove page ' + page.page_no + '? This deletes it immediately.')) return;
    setErr('');
    try {
      await api.deletePage(page.id);
    } catch (e: any) {
      setErr(e.message);
      return;
    }
    onPages();
  }
  const sel = selIdx !== null ? regions[selIdx] : null;
  const working = page.status === 'queued' || page.status === 'processing';
  const pill = page.status === 'recognized' || page.status === 'no_text' ? 'ok' : page.status === 'failed' ? 'bad' : 'busy';
  return (
    <div id={'page-' + page.page_no} style={{ border: '1px solid #ccc', margin: '12px 0', padding: 12 }}>
      <p>Page {page.page_no}
        <span className={'status-pill ' + pill}>{working && <span className="spin" aria-hidden="true" />}{page.status === 'no_text' ? 'no text' : page.status}</span>
        <span style={{ color: '#595959' }}> (turns {prep.quarterTurnsCw || 0}, straighten {Number(prep.fineDegrees || 0).toFixed(1)}°{prep.crop ? ', cropped' : ''})</span>
      </p>
      <div style={{ position: 'relative', display: 'inline-block', maxWidth: '100%' }}>
        <img
          ref={imgRef}
          src={api.workingImageUrl(page.id, rev)}
          alt={`Working image of page ${page.page_no} (${page.status}, ${regions.length} regions)`}
          draggable={false}
          style={{ maxWidth: '100%', display: 'block', cursor: cropMode ? 'crosshair' : 'default', touchAction: cropMode ? 'none' : undefined, userSelect: 'none', WebkitUserSelect: 'none' }}
          onLoad={(e) => setNat({ w: (e.target as HTMLImageElement).naturalWidth, h: (e.target as HTMLImageElement).naturalHeight })}
          onDragStart={(e) => e.preventDefault()}
          onPointerDown={(e) => {
            if (!cropMode) return;
            try { (e.currentTarget as Element).setPointerCapture(e.pointerId); } catch { /* ignore */ }
            const p = pos(e.clientX, e.clientY);
            setDrag({ x0: p.x, y0: p.y, x1: p.x, y1: p.y });
          }}
          onPointerMove={(e) => {
            if (!cropMode || !drag) return;
            if (e.pointerType === 'mouse' && e.buttons !== 1) return;
            const p = pos(e.clientX, e.clientY);
            setDrag({ ...drag, x1: p.x, y1: p.y });
          }}
          onPointerUp={(e) => { if (cropMode && drag) { const p = pos(e.clientX, e.clientY); setDrag({ ...drag, x1: p.x, y1: p.y }); } }}
          onPointerCancel={() => { if (cropMode) setDrag(null); }}
          onClick={() => { if (!cropMode) setSelIdx(null); }}
        />
        {nat.w > 0 && (
          <svg viewBox={`0 0 ${nat.w} ${nat.h}`} style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', pointerEvents: 'none' }}>
            {regions.map((rg: any, i: number) => (
              <polygon
                key={i}
                points={rg.polygon.map((p: number[]) => p.join(',')).join(' ')}
                fill={i === selIdx ? 'rgba(0,120,255,0.35)' : 'rgba(0,120,255,0.12)'}
                stroke={i === selIdx ? '#005fcc' : '#0078ff'}
                strokeWidth={Math.max(nat.w / 500, 2)}
                style={{ pointerEvents: cropMode ? 'none' : 'auto', cursor: cropMode ? 'crosshair' : 'pointer' }}
                onClick={(e) => { e.stopPropagation(); setSelIdx(i); }}
              />
            ))}
            {cropMode && drag && (() => {
              const r = dragRect();
              if (!r) return null;
              return <rect x={r[0]} y={r[1]} width={r[2] - r[0]} height={r[3] - r[1]} fill="rgba(0,200,0,0.15)" stroke="#00a000" strokeWidth={Math.max(nat.w / 500, 2)} strokeDasharray={`${Math.max(nat.w / 250, 4)}`} />;
            })()}
          </svg>
        )}
      </div>
      <div>
        <button onClick={() => turn(3)}>Left</button>
        {' '}<button onClick={() => turn(1)}>Right</button>
        {' '}Straighten <input type="range" min={-10} max={10} step={0.5} value={fine} onChange={(e) => setFine(Number(e.target.value))} /> {fine.toFixed(1)}°
        {' '}<button onClick={applyStraighten}>Apply</button>
        {' '}<button onClick={() => { setCropMode(!cropMode); setDrag(null); }}>{cropMode ? 'Cancel crop' : 'Crop mode'}</button>
        {cropMode && <button onClick={applyCrop} disabled={!dragRect()}>Apply crop</button>}
        {' '}<button onClick={reset}>Reset working</button>
      </div>
      {cropMode && (
        <div>
          <button onClick={() => recognize('selection')}>Recognize selection</button>
          {' '}<button onClick={() => recognize('line')}>Recognize line</button>
          {nat.w === 0 && <span style={{ color: '#7a4a00' }}> image still loading — wait a second, then drag.</span>}
          {drag && <span> draft: [{dragRect()?.join(',')}] (working-image px)</span>}
        </div>
      )}
      {selResult && (
        <div style={{ background: '#eef4ff', padding: 8, marginTop: 8 }}>
          <b>{selResult.kind === 'line' ? 'Line' : 'Selection'} result{selResult.score !== undefined ? ` (score ${Number(selResult.score).toFixed(3)}` : ''}{selResult.ms !== undefined ? `, ${selResult.ms} ms` : ''}{selResult.score !== undefined ? ')' : ''}:</b>
          <pre style={{ whiteSpace: 'pre-wrap' }}>{selResult.text || '(no text)'}</pre>
          <button onClick={() => copyText(selResult.text)}>Copy result</button>
          {' '}<button onClick={() => insertAtCaret(selResult.text)}>Insert at caret</button>
        </div>
      )}
      {regions.length > 0 && (
        <div>
          <p><b>Regions ({regions.length}):</b></p>
          <ul>
            {regions.map((rg: any, i: number) => (
              <li key={i}>
                <button onClick={() => setSelIdx(i)} style={{ fontWeight: i === selIdx ? 'bold' : undefined }}>
                  #{i + 1} {String(rg.text).slice(0, 40) || '(empty)'}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {sel && (
        <div style={{ background: '#f7f7f7', padding: 8 }}>
          <p><b>Region #{(selIdx as number) + 1}</b> — det {Number(sel.detScore).toFixed(3)}, rec {Number(sel.recScore).toFixed(3)}</p>
          <img src={api.regionCropUrl(page.id, selIdx as number)} alt={`Recognizer crop of region ${(selIdx as number) + 1}: ${String(sel.text).slice(0, 60)}`} style={{ maxWidth: 320, border: '1px solid #999' }} />
          <pre style={{ whiteSpace: 'pre-wrap' }}>{sel.text || '(empty)'}</pre>
          <button onClick={() => copyText(sel.text)}>Copy region</button>
          {' '}<button onClick={() => insertAtCaret(sel.text)}>Insert at caret</button>
        </div>
      )}
      <div>
        <button onClick={() => moveDir('up')}>▲</button>
        {' '}<button onClick={() => moveDir('down')}>▼</button>
        {' '}<button onClick={removePage}>Remove page</button>
      </div>
      <p><b>Raw (read-only):</b></p>
      <pre style={{ whiteSpace: 'pre-wrap', background: '#f4f4f4', padding: 8 }}>{page.raw_text || '(no text recognized)'}</pre>
      <p><b>Edited:</b></p>
      <textarea ref={areaRef} value={text} onChange={(e) => markDirty(e.target.value)} rows={4} style={{ width: '100%' }} onKeyDown={(e) => { if ((e.ctrlKey || e.metaKey) && e.key === 's') { e.preventDefault(); save(); } }} />
      <button onClick={save}>Save edit</button>
      {' '}<button onClick={restoreRaw}>Restore Raw</button>
      {' '}<button onClick={reextract}>Re-extract page</button>
      {saved && <span> saved</span>}
      {err && <p style={{ color: 'red' }}>{err}</p>}
      <SpellingPanel text={text} textRev={textRev} lang={spellLang} enabled={spellOn} onReplace={safeReplace} onSelect={selectRange} />
    </div>
  );
}

function Detail({ id, onBack }: { id: string; onBack: () => void }) {
  const [doc, setDoc] = useState<any>(null);
  const [err, setErr] = useState('');
  const [labels, setLabels] = useState(false);
  const [identity, setIdentity] = useState('');
  const [dirty, setDirty] = useState<Record<string, boolean>>({});
  const [spellLang, setSpellLang] = useState('en-US');
  const [spellOn, setSpellOn] = useState(true);
  const [spellTick, setSpellTick] = useState(0);
  const [gaveUp, setGaveUp] = useState(false);
  const anyDirty = Object.values(dirty).some(Boolean);
  useEffect(() => {
    document.title = (doc ? doc.filename : 'Handwriting AI') + (anyDirty ? ' *' : '');
    return () => { document.title = 'Handwriting AI'; };
  }, [doc?.filename, anyDirty]);
  async function refresh(poll = false) {
    try {
      const d = await api.fetchDocument(id);
      setDoc(d);
      return d;
    } catch (e: any) {
      if (!poll) setErr(e.message);
    }
  }
  function watch() {
    let polls = 0;
    const t = setInterval(async () => {
      polls += 1;
      const d = await refresh(true);
      if (d && (d.status === 'ready' || d.status === 'failed')) { clearInterval(t); return; }
      if (polls >= 150) {
        // ~5 minutes: stop hammering and say so. The job keeps running
        // server-side; the user can check back manually.
        clearInterval(t);
        setGaveUp(true);
      }
    }, 2000);
    return () => clearInterval(t);
  }
  useEffect(() => {
    refresh();
    api.getIdentity().then((r) => setIdentity(r.identity)).catch(() => {});
    api.getMe().then((m) => { setSpellLang(m.spelling_lang); setSpellOn(m.spelling_enabled); }).catch(() => {});
    return watch();
  }, [id]);
  async function onPrep() {
    setGaveUp(false);
    const d = await refresh();
    if (d) watch();
  }
  async function onPages() {
    await refresh();
  }
  function onDirty(pid: string, d: boolean) {
    setDirty((prev) => ({ ...prev, [pid]: d }));
  }
  useEffect(() => {
    const guard = (e: BeforeUnloadEvent) => {
      if (Object.values(dirty).some(Boolean)) e.preventDefault();
    };
    window.addEventListener('beforeunload', guard);
    return () => window.removeEventListener('beforeunload', guard);
  }, [dirty]);
  function back() {
    if (anyDirty && !confirm('You have unsaved edits. Leave without saving?')) return;
    onBack();
  }
  async function copyCombined() {
    try {
      await navigator.clipboard.writeText(combined);
    } catch (e: any) {
      setErr('copy failed: ' + e.message);
    }
  }
  if (err) return <div><button onClick={back}>Back</button><p style={{ color: 'red' }}>{err}</p></div>;
  if (!doc) return <div>Loading…</div>;
  const emptyPages = (doc.pages || []).filter((p: any) => !(p.edited_text || p.raw_text)).map((p: any) => p.page_no);
  const totalPages = (doc.pages || []).length;
  const donePages = (doc.pages || []).filter((p: any) => !['queued', 'processing'].includes(p.status)).length;
  const busy = doc.status === 'processing';
  const combined = (doc.pages || []).map((p: any) => {
    const t = p.edited_text || p.raw_text;
    return (labels ? `--- Page ${p.page_no} ---\n` : '') + t;
  }).join('\n\n');
  function jump(no: number) {
    document.getElementById('page-' + no)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
  return (
    <div>
      <button onClick={back}>Back</button>
      <h2>{doc.filename}{anyDirty ? ' *' : ''} [{doc.status}]</h2>
      {busy && !gaveUp && (
        <div role="status" aria-live="polite" style={{ background: '#eef4ff', border: '1px solid #bcd6ff', borderRadius: 10, padding: '10px 12px', margin: '8px 0' }}>
          <span className="spin" aria-hidden="true" /> Recognizing… {donePages} of {totalPages} pages done. This page refreshes automatically.
          <div style={{ background: '#d4e4ff', borderRadius: 6, height: 8, marginTop: 8 }}>
            <div style={{ background: '#0078ff', borderRadius: 6, height: 8, width: totalPages ? Math.round((donePages / totalPages) * 100) + '%' : '0%', transition: 'width .5s' }} />
          </div>
        </div>
      )}
      {busy && gaveUp && (
        <div role="status" style={{ background: '#fff8e6', border: '1px solid #e3c878', borderRadius: 10, padding: '10px 12px', margin: '8px 0' }}>
          Still working after a few minutes — this photo is large, so OCR is taking a while. Nothing is stuck on your end; the server keeps going.
          {' '}<button onClick={() => { setGaveUp(false); refresh().then((d) => { if (d && d.status !== 'ready' && d.status !== 'failed') watch(); }); }}>Check again</button>
        </div>
      )}
      {identity && <p style={{ color: '#555', fontSize: 12 }}>{identity}</p>}
      <label><input type="checkbox" checked={labels} onChange={(e) => setLabels(e.target.checked)} /> Labels (--- Page N ---)</label>
      {(doc.pages || []).length > 1 && (
        <span> Pages: {(doc.pages || []).map((p: any) => (
          <button key={p.id} onClick={() => jump(p.page_no)}>{p.page_no}</button>
        )).reduce((acc: any[], b: any, i: number) => i === 0 ? [b] : [...acc, ' ', b], [])}</span>
      )}
      {' '}<button onClick={() => api.downloadExport(id, 'json', labels)}>Export JSON</button>
      {' '}<button onClick={() => api.downloadExport(id, 'csv', labels)}>Export CSV</button>
      {' '}<button onClick={() => api.downloadExport(id, 'txt', labels)}>Export Text</button>
      {' '}<button onClick={copyCombined}>Copy combined</button>
      {emptyPages.length > 0 && <p style={{ color: '#7a4a00' }}>Warning: pages {emptyPages.join(', ')} contribute empty text.</p>}
      {(doc.pages || []).map((p: any) => <PageCard key={p.id + JSON.stringify(p.prep) + spellTick} page={{ ...p, document: doc.id }} docId={doc.id} onPrep={onPrep} onPages={onPages} onDirty={onDirty} spellLang={spellLang} spellOn={spellOn} />)}
      <SpellingPrefs lang={spellLang} enabled={spellOn} onChange={async () => { try { const m = await api.getMe(); setSpellLang(m.spelling_lang); setSpellOn(m.spelling_enabled); setSpellTick((t) => t + 1); } catch { /* ignore */ } }} />
      <p><b>Combined:</b></p>
      <pre style={{ whiteSpace: 'pre-wrap', background: '#f4f4f4', padding: 8 }}>{combined || '(empty)'}</pre>
      <EvalToggle docId={doc.id} pages={doc.pages || []} />
    </div>
  );
}

function EvalToggle({ docId, pages }: { docId: string; pages: any[] }) {
  const [open, setOpen] = useState(false);
  const [key, setKey] = useState(0);
  return (
    <div style={{ marginTop: 16 }}>
      <button onClick={() => { setOpen(!open); setKey((k) => k + 1); }}>{open ? 'Hide accuracy' : 'Evaluate accuracy'}</button>
      {open && <EvalPanel key={key} docId={docId} pages={pages} onChanged={() => setKey((k) => k + 1)} />}
    </div>
  );
}

export function App() {
  const [view, setView] = useState<View>({ name: 'list' });
  const [authed, setAuthed] = useState<boolean | null>(null);
  useEffect(() => {
    api.listDocuments().then(() => setAuthed(true)).catch(() => setAuthed(false));
    const onHash = () => {
      const v = parseHash();
      if (v) setView(v);
    };
    window.addEventListener('hashchange', onHash);
    const initial = parseHash();
    if (initial) setView(initial);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);
  async function quit() {
    await api.logout();
    setAuthed(false);
    setView({ name: 'auth' });
  }
  async function deleteAccount() {
    if (!confirm('Delete your account, all documents and your dictionary? This cannot be undone.')) return;
    if (!confirm('Really delete everything? Type it out: this is permanent.')) return;
    await api.deleteMe();
    setAuthed(false);
    setView({ name: 'auth' });
  }
  function goHome() {
    window.location.hash = '';
    setView({ name: 'list' });
  }
  const legal = (v: View) =>
    v.name === 'privacy' ? <Privacy /> :
    v.name === 'terms' ? <Terms /> :
    v.name === 'notfound' ? <NotFound onHome={goHome} /> : null;
  if (authed === null) return <div>Loading…</div>;
  if (!authed) {
    const l = legal(view);
    if (l) return <div style={wrap}>{l}<FooterNav /></div>;
    if (view.name === 'forgot') return <div style={wrap}><Forgot onBack={() => setView({ name: 'auth' })} /><FooterNav /></div>;
    if (view.name === 'reset') return <div style={wrap}><Reset uid={view.uid} token={view.token} onDone={() => { setAuthed(false); setView({ name: 'auth' }); }} /><FooterNav /></div>;
    if (view.name === 'verify') return <div style={wrap}><Verify uid={view.uid} token={view.token} onDone={() => { setAuthed(false); setView({ name: 'auth' }); }} /><FooterNav /></div>;
    return <div style={wrap}><Auth onDone={() => { setAuthed(true); setView({ name: 'list' }); }} /><FooterNav /></div>;
  }
  {
    const l = legal(view);
    if (l) return <div style={wrap}><p><button onClick={goHome}>Back</button></p>{l}<FooterNav /></div>;
  }
  if (view.name === 'forgot') return <div style={wrap}><Forgot onBack={goHome} /><FooterNav /></div>;
  if (view.name === 'reset') return <div style={wrap}><Reset uid={view.uid} token={view.token} onDone={goHome} /><FooterNav /></div>;
  if (view.name === 'verify') return <div style={wrap}><Verify uid={view.uid} token={view.token} onDone={goHome} /><FooterNav /></div>;
  return (
    <div style={wrap}>
      <p><button onClick={quit}>Log out</button> <button onClick={deleteAccount} title="Delete account and all data">Delete account</button></p>
      {view.name === 'list' && <List onOpen={(id) => setView({ name: 'detail', id })} />}
      {view.name === 'detail' && <Detail id={view.id} onBack={() => setView({ name: 'list' })} />}
    </div>
  );
}

function FooterNav() {
  return (
    <p style={{ marginTop: 32, fontSize: 12, color: '#555', textAlign: 'center' }}>
      <a href="#/privacy">Privacy</a> · <a href="#/terms">Terms</a>
    </p>
  );
}

const wrap: React.CSSProperties = { fontFamily: 'system-ui', maxWidth: 760, margin: '2rem auto', padding: '0 1rem' };

createRoot(document.getElementById('root')!).render(<App />);
