import React, { useState } from 'react';
import { uploadDocument, fetchDocument } from './api';

export function App() {
  const [docId, setDocId] = useState<string>('');
  const [text, setText] = useState<string>('Upload a PDF or images to begin.');
  const [busy, setBusy] = useState(false);

  async function onFiles(files: FileList | null) {
    if (!files || files.length === 0) return;
    setBusy(true);
    try {
      const id = await uploadDocument(Array.from(files));
      setDocId(id);
      for (let i = 0; i < 30; i++) {
        const doc = await fetchDocument(id);
        if (doc.status === 'ready') { setText(doc.combined_text || '(no text recognized)'); break; }
        if (doc.status === 'failed') { setText('Failed: ' + (doc.error || '')); break; }
        setText('Processing… (' + doc.status + ')');
        await new Promise((r) => setTimeout(r, 2000));
      }
    } catch (e: any) {
      setText('Upload failed: ' + (e?.message || e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div style={{ fontFamily: 'system-ui', maxWidth: 720, margin: '2rem auto', padding: '0 1rem' }}>
      <h1>Handwriting AI (web)</h1>
      <p>Raw OCR stays read-only. Edit a copy per page (M2 adds per-page editing).</p>
      <input type="file" multiple accept=".pdf,.jpg,.jpeg,.png" disabled={busy} onChange={(e) => onFiles(e.target.files)} />
      {docId && <p>Document: {docId}</p>}
      <pre style={{ whiteSpace: 'pre-wrap', background: '#f4f4f4', padding: 12 }}>{text}</pre>
    </div>
  );
}
