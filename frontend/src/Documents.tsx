import { useEffect, useRef, useState } from 'react';
import * as api from './api';
import { DocumentStatus } from './Workspace';

type DocumentSummary = {
  id: string;
  filename: string;
  kind: string;
  pages?: unknown[];
  status: string;
};

const acceptedFiles = '.pdf,.jpg,.jpeg,.png,.heic,.heif';

export function Documents({ onOpen }: { onOpen: (id: string, uploadNotice?: string) => void }) {
  const [docs, setDocs] = useState<DocumentSummary[] | null>(null);
  const [search, setSearch] = useState('');
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState('');
  const input = useRef<HTMLInputElement>(null);
  const uploading = useRef(false);

  async function refresh() {
    setError('');
    try {
      const result = await api.listDocuments();
      setDocs(Array.isArray(result) ? result : result.results || []);
    } catch (failure) {
      setDocs((current) => current ?? []);
      setError(failure instanceof Error ? failure.message : 'Could not load your documents.');
    }
  }

  useEffect(() => { refresh(); }, []);

  async function upload(files: File[]) {
    if (!files.length || uploading.current) return;
    uploading.current = true;
    setBusy(true);
    setError('');
    try {
      const { id, skipped } = await api.uploadDocument(files);
      const notice = skipped?.length
        ? 'Skipped files: ' + skipped.map(({ name, reason }) => `${name} (${reason})`).join(', ')
        : undefined;
      onOpen(id, notice);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not upload these files.');
    } finally {
      uploading.current = false;
      setBusy(false);
    }
  }

  async function remove(doc: DocumentSummary) {
    if (!confirm(`Delete “${doc.filename}” and all its pages?`)) return;
    setError('');
    try {
      await api.deleteDocument(doc.id);
      setDocs((current) => current?.filter((item) => item.id !== doc.id) ?? []);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not delete the document.');
    }
  }

  const query = search.trim().toLocaleLowerCase();
  const matches = (docs ?? []).filter((doc) => doc.filename.toLocaleLowerCase().includes(query));
  return (
    <div className="workspace-library">
      <header className="workspace-heading">
        <h1>Documents</h1>
        <p>Upload handwritten pages, then review and edit the recognized text.</p>
      </header>

      <section className="library-upload" aria-labelledby="upload-heading" data-dragging={dragging}
        onDragOver={(event) => {
          if (!event.dataTransfer.types.includes('Files')) return;
          event.preventDefault();
          event.dataTransfer.dropEffect = busy ? 'none' : 'copy';
          if (!busy) setDragging(true);
        }}
        onDragLeave={(event) => {
          if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) setDragging(false);
        }}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          upload(Array.from(event.dataTransfer.files));
        }}>
        <div className="library-upload-content">
          <h2 id="upload-heading">Upload handwritten pages</h2>
          <p>Choose one PDF or a batch of JPG, PNG, or HEIC images.</p>
          <input ref={input} type="file" accept={acceptedFiles} multiple hidden disabled={busy} aria-label="Upload documents"
            onChange={(event) => {
              const files = Array.from(event.currentTarget.files ?? []);
              event.currentTarget.value = '';
              upload(files);
            }} />
          <div className="library-upload-actions">
            <button type="button" className="workspace-button library-upload-button" disabled={busy}
              onClick={() => input.current?.click()}>{busy ? 'Uploading…' : 'Choose files'}</button>
            <span className="library-drop-hint" role="status">{dragging ? 'Drop to upload' : 'or drop files here'}</span>
          </div>
        </div>
      </section>

      {error && (
        <div className="workspace-alert is-error" role="alert">
          {error}
          <button type="button" className="workspace-button" onClick={refresh}>Refresh library</button>
        </div>
      )}

      <section className="library-section" aria-labelledby="library-heading">
        <header className="library-heading">
          <div>
            <h2 id="library-heading">Your library</h2>
            {docs && <p>{query ? `${matches.length} of ${docs.length}` : docs.length} {docs.length === 1 ? 'document' : 'documents'}</p>}
          </div>
          {!!docs?.length && <input className="workspace-field library-search" type="search" aria-label="Search documents"
            placeholder="Search by filename" value={search} onChange={(event) => setSearch(event.target.value)} />}
        </header>
        {docs === null ? <p className="library-empty" role="status">Loading documents…</p> : matches.length ? (
          <ul className="library-files" aria-label="Uploaded documents">
            {matches.map((doc) => (
              <li className="library-file" key={doc.id}>
                <span className="library-file-type" aria-hidden="true">{doc.kind === 'pdf' ? 'PDF' : 'IMG'}</span>
                <div className="library-file-name">
                  <button type="button" className="workspace-text-button" onClick={() => onOpen(doc.id)}>{doc.filename}</button>
                  {doc.pages && <span>{doc.pages.length} {doc.pages.length === 1 ? 'page' : 'pages'}</span>}
                </div>
                <DocumentStatus status={doc.status} />
                <button type="button" className="workspace-button workspace-quiet is-danger"
                  aria-label={`Delete ${doc.filename}`} onClick={() => remove(doc)}>Delete</button>
              </li>
            ))}
          </ul>
        ) : (
          <div className="library-empty">
            <span className="workspace-paper-icon" aria-hidden="true" />
            <h3>{query ? 'No matching documents' : 'No documents yet'}</h3>
            <p>{query ? 'Try a different filename.' : 'Your uploaded files will appear here.'}</p>
          </div>
        )}
      </section>
    </div>
  );
}
