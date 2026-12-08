import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import * as api from './api';

type View = { name: 'auth' } | { name: 'list' } | { name: 'detail'; id: string };

function Auth({ onDone }: { onDone: () => void }) {
  const [mode, setMode] = useState<'login' | 'signup'>('login');
  const [u, setU] = useState('');
  const [p, setP] = useState('');
  const [err, setErr] = useState('');
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setErr('');
    try {
      if (mode === 'login') await api.login(u, p);
      else await api.signup(u, p);
      onDone();
    } catch (e: any) {
      setErr(e.message + (mode === 'signup' ? ' (password needs 12+ chars)' : ''));
    }
  }
  return (
    <div>
      <h1>Handwriting AI</h1>
      <p>Raw OCR stays read-only. Edit a copy per page.</p>
      <form onSubmit={submit}>
        <input placeholder="username" value={u} onChange={(e) => setU(e.target.value)} />
        <input placeholder="password" type="password" value={p} onChange={(e) => setP(e.target.value)} />
        <button type="submit">{mode === 'login' ? 'Log in' : 'Sign up'}</button>
      </form>
      <button onClick={() => setMode(mode === 'login' ? 'signup' : 'login')}>
        Switch to {mode === 'login' ? 'sign up' : 'log in'}
      </button>
      {err && <p style={{ color: 'red' }}>{err}</p>}
    </div>
  );
}

function List({ onOpen }: { onOpen: (id: string) => void }) {
  const [docs, setDocs] = useState<any[]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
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
    try {
      const id = await api.uploadDocument(Array.from(files));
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

function PageCard({ page, onPrep }: { page: any; onPrep: () => void }) {
  const [text, setText] = useState(page.edited_text || '');
  const [saved, setSaved] = useState(false);
  const [err, setErr] = useState('');
  const [rev, setRev] = useState(0);
  const [fine, setFine] = useState(0);
  const [cropMode, setCropMode] = useState(false);
  const [drag, setDrag] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null);
  const imgRef = React.useRef<HTMLImageElement>(null);
  const prep = page.prep || {};
  useEffect(() => { setText(page.edited_text || ''); setSaved(false); }, [page.id]);
  useEffect(() => { setFine(Number(prep.fineDegrees || 0)); setRev((r) => r + 1); }, [JSON.stringify(prep)]);
  async function save() {
    setErr('');
    try {
      await api.updatePage(page.id, text);
      setSaved(true);
    } catch (e: any) {
      setErr(e.message);
    }
  }
  async function turn(dir: 1 | 3) {
    setErr('');
    try {
      const cur = Number(prep.quarterTurnsCw || 0);
      await api.updatePrep(page.id, { quarterTurnsCw: (cur + dir) % 4, fineDegrees: Number(prep.fineDegrees || 0) });
      onPrep();
    } catch (e: any) {
      if (!String(e.message).includes('409')) setErr(e.message);
    }
  }
  async function applyStraighten() {
    setErr('');
    try {
      await api.updatePrep(page.id, { fineDegrees: fine });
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
      onPrep();
    } catch (e: any) {
      if (!String(e.message).includes('409')) setErr(e.message);
    }
  }
  function pos(e: React.MouseEvent) {
    const img = imgRef.current!;
    const r = img.getBoundingClientRect();
    const sx = img.naturalWidth / r.width;
    const sy = img.naturalHeight / r.height;
    return { x: Math.round((e.clientX - r.left) * sx), y: Math.round((e.clientY - r.top) * sy) };
  }
  async function applyCrop() {
    if (!drag) return;
    const x0 = Math.min(drag.x0, drag.x1), y0 = Math.min(drag.y0, drag.y1);
    const x1 = Math.max(drag.x0, drag.x1), y1 = Math.max(drag.y0, drag.y1);
    if (x1 - x0 < 8 || y1 - y0 < 8) { setErr('drag a larger rectangle'); return; }
    setErr('');
    try {
      await api.updatePrep(page.id, { crop: [x0, y0, x1, y1] });
      setDrag(null);
      setCropMode(false);
      onPrep();
    } catch (e: any) {
      if (!String(e.message).includes('409')) setErr(e.message);
    }
  }
  return (
    <div style={{ border: '1px solid #ccc', margin: '12px 0', padding: 12 }}>
      <p>Page {page.page_no} — {page.status} (turns {prep.quarterTurnsCw || 0}, straighten {Number(prep.fineDegrees || 0).toFixed(1)}°{prep.crop ? ', cropped' : ''})</p>
      <img
        ref={imgRef}
        src={api.workingImageUrl(page.id, rev)}
        alt={'page ' + page.page_no}
        style={{ maxWidth: '100%', cursor: cropMode ? 'crosshair' : 'default' }}
        onMouseDown={(e) => { if (cropMode) { const p = pos(e); setDrag({ x0: p.x, y0: p.y, x1: p.x, y1: p.y }); } }}
        onMouseMove={(e) => { if (cropMode && drag && e.buttons === 1) { const p = pos(e); setDrag({ ...drag, x1: p.x, y1: p.y }); } }}
        onMouseUp={(e) => { if (cropMode && drag) { const p = pos(e); setDrag({ ...drag, x1: p.x, y1: p.y }); } }}
      />
      <div>
        <button onClick={() => turn(3)}>Left</button>
        {' '}<button onClick={() => turn(1)}>Right</button>
        {' '}Straighten <input type="range" min={-10} max={10} step={0.5} value={fine} onChange={(e) => setFine(Number(e.target.value))} /> {fine.toFixed(1)}°
        {' '}<button onClick={applyStraighten}>Apply</button>
        {' '}<button onClick={() => { setCropMode(!cropMode); setDrag(null); }}>{cropMode ? 'Cancel crop' : 'Crop mode'}</button>
        {cropMode && <button onClick={applyCrop} disabled={!drag}>Apply crop</button>}
        {' '}<button onClick={reset}>Reset working</button>
      </div>
      {drag && <p>crop draft: [{drag.x0},{drag.y0}]–[{drag.x1},{drag.y1}] (working-image px)</p>}
      <p><b>Raw (read-only):</b></p>
      <pre style={{ whiteSpace: 'pre-wrap', background: '#f4f4f4', padding: 8 }}>{page.raw_text || '(no text recognized)'}</pre>
      <p><b>Edited:</b></p>
      <textarea value={text} onChange={(e) => { setText(e.target.value); setSaved(false); }} rows={4} style={{ width: '100%' }} />
      <button onClick={save}>Save edit</button>
      {saved && <span> saved</span>}
      {err && <p style={{ color: 'red' }}>{err}</p>}
    </div>
  );
}

function Detail({ id, onBack }: { id: string; onBack: () => void }) {
  const [doc, setDoc] = useState<any>(null);
  const [err, setErr] = useState('');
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
    const t = setInterval(async () => {
      const d = await refresh(true);
      if (d && (d.status === 'ready' || d.status === 'failed')) clearInterval(t);
    }, 2000);
    return () => clearInterval(t);
  }
  useEffect(() => {
    refresh();
    return watch();
  }, [id]);
  async function onPrep() {
    const d = await refresh();
    if (d) watch();
  }
  if (err) return <div><button onClick={onBack}>Back</button><p style={{ color: 'red' }}>{err}</p></div>;
  if (!doc) return <div>Loading…</div>;
  const combined = (doc.pages || []).map((p: any) => p.edited_text || p.raw_text).join('\n');
  return (
    <div>
      <button onClick={onBack}>Back</button>
      <h2>{doc.filename} [{doc.status}]</h2>
      <button onClick={() => api.downloadExport(id, 'json')}>Export JSON</button>
      {' '}<button onClick={() => api.downloadExport(id, 'csv')}>Export CSV</button>
      {(doc.pages || []).map((p: any) => <PageCard key={p.id + JSON.stringify(p.prep)} page={p} onPrep={onPrep} />)}
      <p><b>Combined:</b></p>
      <pre style={{ whiteSpace: 'pre-wrap', background: '#f4f4f4', padding: 8 }}>{combined || '(empty)'}</pre>
    </div>
  );
}

export function App() {
  const [view, setView] = useState<View>({ name: 'list' });
  const [authed, setAuthed] = useState<boolean | null>(null);
  useEffect(() => {
    api.listDocuments().then(() => setAuthed(true)).catch(() => setAuthed(false));
  }, []);
  async function quit() {
    await api.logout();
    setAuthed(false);
    setView({ name: 'auth' });
  }
  if (authed === null) return <div>Loading…</div>;
  if (!authed) return <div style={wrap}><Auth onDone={() => { setAuthed(true); setView({ name: 'list' }); }} /></div>;
  return (
    <div style={wrap}>
      <p><button onClick={quit}>Log out</button></p>
      {view.name === 'list' && <List onOpen={(id) => setView({ name: 'detail', id })} />}
      {view.name === 'detail' && <Detail id={view.id} onBack={() => setView({ name: 'list' })} />}
    </div>
  );
}

const wrap: React.CSSProperties = { fontFamily: 'system-ui', maxWidth: 760, margin: '2rem auto', padding: '0 1rem' };

createRoot(document.getElementById('root')!).render(<App />);
