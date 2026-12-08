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

function PageCard({ page }: { page: any }) {
  const [text, setText] = useState(page.edited_text || '');
  const [saved, setSaved] = useState(false);
  const [err, setErr] = useState('');
  useEffect(() => { setText(page.edited_text || ''); setSaved(false); }, [page.id]);
  async function save() {
    setErr('');
    try {
      await api.updatePage(page.id, text);
      setSaved(true);
    } catch (e: any) {
      setErr(e.message);
    }
  }
  return (
    <div style={{ border: '1px solid #ccc', margin: '12px 0', padding: 12 }}>
      <p>Page {page.page_no} — {page.status}</p>
      {page.image && <img src={api.imageUrl(page.image)} alt={'page ' + page.page_no} style={{ maxWidth: '100%' }} />}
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
  useEffect(() => {
    refresh();
    const t = setInterval(async () => {
      const d = await refresh(true);
      if (d && (d.status === 'ready' || d.status === 'failed')) clearInterval(t);
    }, 2000);
    return () => clearInterval(t);
  }, [id]);
  if (err) return <div><button onClick={onBack}>Back</button><p style={{ color: 'red' }}>{err}</p></div>;
  if (!doc) return <div>Loading…</div>;
  const combined = (doc.pages || []).map((p: any) => p.edited_text || p.raw_text).join('\n');
  return (
    <div>
      <button onClick={onBack}>Back</button>
      <h2>{doc.filename} [{doc.status}]</h2>
      <button onClick={() => api.downloadExport(id, 'json')}>Export JSON</button>
      {' '}<button onClick={() => api.downloadExport(id, 'csv')}>Export CSV</button>
      {(doc.pages || []).map((p: any) => <PageCard key={p.id} page={p} />)}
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
