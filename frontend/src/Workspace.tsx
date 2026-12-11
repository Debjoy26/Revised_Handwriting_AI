import { useState, type ReactNode } from 'react';
import './workspace.css';

export type AccountActions = {
  onLogout: () => Promise<void>;
  onDeleteAccount: () => Promise<void>;
};

export function Workspace({ children, onDocuments, onLogout, onDeleteAccount }: AccountActions & {
  children: ReactNode;
  onDocuments?: () => void;
}) {
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function accountAction(action: () => Promise<void>) {
    setError('');
    setBusy(true);
    try {
      await action();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not update your account.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="workspace">
      <a className="workspace-skip" href="#workspace-content" onClick={(event) => {
        event.preventDefault();
        document.getElementById('workspace-content')?.focus();
      }}>Skip to content</a>
      <aside className="workspace-sidebar">
        <div className="workspace-brand">
          <img src="/favicon.svg" width="24" height="24" alt="" />
          Handwriting AI
        </div>
        <nav className="workspace-nav" aria-label="Workspace">
          {onDocuments
            ? <button type="button" className="workspace-nav-item" onClick={onDocuments}>
                <span className="workspace-paper-icon" aria-hidden="true" />Documents
              </button>
            : <span className="workspace-nav-item" aria-current="page">
                <span className="workspace-paper-icon" aria-hidden="true" />Documents
              </span>}
        </nav>
        <details className="workspace-menu workspace-account">
          <summary className="workspace-button">Account</summary>
          <div className="workspace-menu-items">
            <button type="button" disabled={busy} onClick={() => accountAction(onLogout)}>Log out</button>
            <button type="button" className="is-danger" disabled={busy} onClick={() => accountAction(onDeleteAccount)}>Delete account</button>
          </div>
        </details>
      </aside>
      <main className="workspace-main" id="workspace-content" tabIndex={-1}>
        {error && <p className="workspace-alert is-error" role="alert">{error}</p>}
        {children}
      </main>
    </div>
  );
}

const statusLabels: Record<string, string> = {
  ready: 'Ready',
  recognized: 'Recognized',
  no_text: 'No text found',
  queued: 'Queued',
  processing: 'Processing',
  failed: 'Failed',
};

export function DocumentStatus({ status }: { status: string }) {
  const tone = status === 'failed' ? 'failed'
    : status === 'ready' || status === 'recognized' ? 'ready'
    : status === 'queued' || status === 'processing' ? 'working'
    : 'neutral';
  return <span className="workspace-status" data-tone={tone}>{statusLabels[status] ?? status}</span>;
}
