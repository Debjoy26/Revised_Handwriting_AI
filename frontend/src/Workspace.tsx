import { useEffect, useRef, useState, type ReactNode } from 'react';
import * as api from './api';
import './workspace.css';

export type AccountActions = {
  onLogout: () => Promise<void>;
  onDeleteAccount: () => Promise<void>;
  onAccount?: () => void;
};

export function Workspace({ children, onDocuments, onLogout, onDeleteAccount, onAccount }: AccountActions & {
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
      setError(api.friendlyErrorMessage(failure, 'Could not complete that account action. Please try again.'));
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
            {onAccount && (
              <button type="button" disabled={busy} onClick={(event) => {
                event.currentTarget.closest('details')?.removeAttribute('open');
                onAccount();
              }}>Account details</button>
            )}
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

type MeInfo = {
  username: string;
  email?: string;
  role: string;
  date_joined?: string;
};

const roleLabels: Record<string, string> = {
  user: 'User',
  admin: 'Admin',
  superadmin: 'Super admin',
};

function formatMemberSince(value?: string): string {
  if (!value) return '';
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

export function AccountPanel({ onDocuments, onLogout }: { onDocuments: () => void; onLogout: () => Promise<void> }) {
  const [me, setMe] = useState<MeInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  async function load() {
    setLoading(true);
    setError('');
    try {
      const info = await api.getMe();
      setMe(info as MeInfo);
    } catch (e: any) {
      setError(api.friendlyErrorMessage(e, 'We could not load your account details. Please try again.'));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
    return () => { if (timerRef.current) clearTimeout(timerRef.current); };
  }, []);

  async function copyUsername() {
    if (!me?.username) return;
    try {
      await navigator.clipboard.writeText(me.username);
      setCopied(true);
      if (timerRef.current) clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => setCopied(false), 1800);
    } catch {
      setError('Could not copy to clipboard — you can select the username text above.');
    }
  }

  async function logoutNow() {
    setBusy(true);
    setError('');
    try {
      await onLogout();
    } catch (e: any) {
      setError(api.friendlyErrorMessage(e, 'We could not log you out. Please try again.'));
      setBusy(false);
    }
  }

  return (
    <div className="account-page">
      <button type="button" className="workspace-text-button account-back" onClick={onDocuments}>← All documents</button>
      <header className="workspace-heading account-heading">
        <h1>Account</h1>
        <p>Your sign-in details and account information.</p>
      </header>

      <section className="account-card" aria-labelledby="account-details-title" aria-busy={loading}>
        <h2 id="account-details-title">Your details</h2>
        {loading ? (
          <div className="account-skeleton" role="status">
            <span className="sr-only">Loading account details…</span>
            <span className="skeleton skeleton-line" style={{ width: '65%' }} aria-hidden="true" />
            <span className="skeleton skeleton-line" style={{ width: '78%' }} aria-hidden="true" />
            <span className="skeleton skeleton-line" style={{ width: '50%' }} aria-hidden="true" />
            <span className="skeleton skeleton-line" style={{ width: '58%' }} aria-hidden="true" />
          </div>
        ) : error && !me ? (
          <div>
            <p className="workspace-alert is-error" role="alert">{error}</p>
            <button type="button" className="workspace-button" onClick={load}>Try again</button>
          </div>
        ) : me ? (
          <>
            {error && <p className="workspace-alert is-error" role="alert">{error}</p>}
            <dl className="account-fields">
              <div className="account-field">
                <dt>Username</dt>
                <dd>
                  <code className="account-value-code">{me.username}</code>
                  <button type="button" className="account-copy" onClick={copyUsername}
                    aria-label={copied ? 'Username copied' : 'Copy username'}>
                    {copied ? 'Copied ✓' : 'Copy'}
                  </button>
                  {copied && <span className="sr-only" role="status">Username copied to clipboard</span>}
                </dd>
              </div>
              <div className="account-field">
                <dt>Email</dt>
                <dd>{me.email ? me.email : <span className="account-empty-value">No email on file</span>}</dd>
              </div>
              <div className="account-field">
                <dt>Account type</dt>
                <dd>{roleLabels[me.role] ?? me.role}</dd>
              </div>
              {me.date_joined && (
                <div className="account-field">
                  <dt>Member since</dt>
                  <dd>{formatMemberSince(me.date_joined)}</dd>
                </div>
              )}
            </dl>
            <p className="account-note">
              Sign in with your <strong>username</strong> (<code className="account-value-code">{me.username}</code>) and your password.
              Your username and email are read-only here.
            </p>
          </>
        ) : null}
      </section>

      <section className="account-card account-help-card" aria-labelledby="account-password-title">
        <h2 id="account-password-title">Password &amp; sign-in</h2>
        <p>
          Forgot your password? Log out, then choose <strong>Forgot password?</strong> on the sign-in screen and enter
          your account email. We’ll send a one-time reset link (check your spam folder if it doesn’t arrive).
        </p>
        <button type="button" className="workspace-button" disabled={busy} onClick={logoutNow}>
          {busy ? 'Logging out…' : 'Log out'}
        </button>
      </section>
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
