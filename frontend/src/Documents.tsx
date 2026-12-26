import { useEffect, useRef, useState } from 'react';
import * as api from './api';
import { DocumentStatus } from './Workspace';

type DocumentSummary = {
  id: string;
  filename: string;
  kind: string;
  pages?: unknown[];
  page_count?: number;
  created?: string;
  status: string;
};

const acceptedFiles = '.pdf,.jpg,.jpeg,.png,.heic,.heif';

export function Documents({ onOpen }: { onOpen: (id: string, uploadNotice?: string) => void }) {
  const [docs, setDocs] = useState<DocumentSummary[] | null>(null);
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [pageNum, setPageNum] = useState(1);
  const [totalCount, setTotalCount] = useState(0);
  const [hasNext, setHasNext] = useState(false);
  const [hasPrev, setHasPrev] = useState(false);
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState('');
  const input = useRef<HTMLInputElement>(null);
  const uploading = useRef(false);

  // Debounce search input (300ms) so each keystroke doesn't fire an API request.
  useEffect(() => {
    const t = setTimeout(() => {
      setDebouncedSearch(search);
      setPageNum(1);
    }, 300);
    return () => clearTimeout(t);
  }, [search]);

  async function refresh() {
    setError('');
    try {
      const result = await api.listDocuments({ page: pageNum, q: debouncedSearch });
      const rows = Array.isArray(result) ? result : result.results || [];
      setDocs(rows);
      setTotalCount(typeof result?.count === 'number' ? result.count : rows.length);
      setHasNext(!Array.isArray(result) && !!result.next);
      setHasPrev(!Array.isArray(result) && !!result.previous);
    } catch (failure) {
      setDocs((current) => current ?? []);
      setError(failure instanceof Error ? failure.message : 'Could not load your documents.');
    }
  }

  useEffect(() => { refresh(); }, [pageNum, debouncedSearch]);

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
      setTotalCount((c) => Math.max(0, c - 1));
      if (docs && docs.length === 1 && pageNum > 1) setPageNum((p) => p - 1);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not delete the document.');
    }
  }

  const query = debouncedSearch.trim();
  const matches = docs ?? [];
  const totalPages = Math.max(1, Math.ceil(totalCount / 25));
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
            {docs && <p>{query ? `${totalCount} matching` : totalCount} {totalCount === 1 ? 'document' : 'documents'}</p>}
          </div>
          {docs && (totalCount > 0 || search.length > 0) && (
            <input className="workspace-field library-search" type="search" aria-label="Search documents"
              placeholder="Search by filename" value={search} onChange={(event) => setSearch(event.target.value)} />
          )}
        </header>
        {docs === null ? (
          <div role="status" aria-label="Loading documents" aria-busy="true">
            <span className="sr-only">Loading documents…</span>
            <ul className="library-files" aria-hidden="true">
              {[0, 1, 2, 3].map((k) => (
                <li className="library-file" key={k}>
                  <span className="skeleton skeleton-box" />
                  <div className="library-file-name">
                    <span className="skeleton skeleton-line" style={{ width: '55%' }} />
                    <span className="skeleton skeleton-line" style={{ width: '28%' }} />
                  </div>
                  <span className="skeleton skeleton-pill" />
                  <span className="skeleton skeleton-btn" />
                </li>
              ))}
            </ul>
          </div>
        ) : matches.length ? (
          <>
          <ul className="library-files" aria-label="Uploaded documents">
            {matches.map((doc) => {
              const pagesCount = doc.page_count !== undefined ? doc.page_count : doc.pages?.length;
              return (
              <li className="library-file" key={doc.id}>
                <span className="library-file-type" aria-hidden="true">{doc.kind === 'pdf' ? 'PDF' : 'IMG'}</span>
                <div className="library-file-name">
                  <button type="button" className="workspace-text-button" onClick={() => onOpen(doc.id)}>{doc.filename}</button>
                  <span>
                    {pagesCount !== undefined && `${pagesCount} ${pagesCount === 1 ? 'page' : 'pages'}`}
                    {doc.created ? `${pagesCount !== undefined ? ' · ' : ''}${new Date(doc.created).toLocaleDateString()}` : ''}
                  </span>
                </div>
                <DocumentStatus status={doc.status} />
                <button type="button" className="workspace-button workspace-quiet is-danger"
                  aria-label={`Delete ${doc.filename}`} onClick={() => remove(doc)}>Delete</button>
              </li>
              );
            })}
          </ul>
          {(totalCount > 25 || pageNum > 1) && (
            <div className="workspace-actions library-pager">
              <button type="button" className="workspace-button workspace-quiet" disabled={!hasPrev} onClick={() => setPageNum((p) => Math.max(1, p - 1))}>Previous</button>
              <span role="status">Page {pageNum} of {totalPages}</span>
              <button type="button" className="workspace-button workspace-quiet" disabled={!hasNext} onClick={() => setPageNum((p) => p + 1)}>Next</button>
            </div>
          )}
          </>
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
