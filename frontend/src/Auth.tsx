import { useEffect, useId, useState, type FormEvent, type ReactNode } from 'react';
import * as api from './api';
import { MIN_SCORE, StrengthMeter, strengthScore } from './Strength';

function AuthLayout({ title, intro, children }: { title: string; intro?: ReactNode; children: ReactNode }) {
  const heading = useId();
  return (
    <div className="auth-layout">
      <div className="auth-wordmark">
        <img src="/favicon.svg" width="24" height="24" alt="" />
        <span>Handwriting AI</span>
      </div>
      <aside className="auth-hero">
        <div className="auth-hero-copy">
          <p className="auth-hero-title">Handwritten notes,<br />editable text.</p>
          <p>Upload a photo or scan, review the transcript, and export it when you’re ready.</p>
        </div>
      </aside>
      <main className="auth-pane" aria-labelledby={heading}>
        <div className="auth-content">
          <div className="auth-card">
            <header className="auth-header">
              <h1 id={heading}>{title}</h1>
              {intro && <p>{intro}</p>}
            </header>
            {children}
          </div>
        </div>
        <nav className="auth-footer" aria-label="Legal">
          <a href="#/privacy">Privacy policy</a>
          <a href="#/terms">Terms of service</a>
        </nav>
      </main>
    </div>
  );
}

function AuthError({ children }: { children: string }) {
  return children ? <p className="auth-message auth-error" role="alert">{children}</p> : null;
}

function errorMessage(error: unknown, fallback: string) {
  if (!(error instanceof api.ApiError)) return fallback;
  if (error.status === 429) {
    return error.retryAfter
      ? `Too many attempts. Try again in ${error.retryAfter} seconds.`
      : 'Too many attempts. Wait a moment and try again.';
  }
  const code = error.response?.code;
  if (code === 'invalid' || error.response?.detail === 'invalid credentials') {
    return 'Incorrect username or password. Please try again.';
  }
  if (code === 'unverified' || String(error.response?.detail || '').includes('not verified')) {
    return 'Please verify your email address before signing in. Check your inbox for the verification link.';
  }
  const fields = { detail: '', username: 'Username', email: 'Email address', password: 'Password', accept_terms: '' };
  for (const [field, label] of Object.entries(fields)) {
    const value = error.response?.[field];
    const message = Array.isArray(value) ? value[0] : value;
    if (typeof message === 'string') return label ? `${label}: ${message}` : message;
  }
  return fallback;
}

function PasswordField({ value, onChange, newPassword = false, label = 'Password', action }: {
  value: string;
  onChange: (value: string) => void;
  newPassword?: boolean;
  label?: string;
  action?: ReactNode;
}) {
  const field = useId();
  const [visible, setVisible] = useState(false);
  const hint = field + '-hint';
  return (
    <div className="auth-field">
      <div className="auth-label-row">
        <label htmlFor={field}>{label}</label>
        {action}
      </div>
      <div className="auth-password">
        <input id={field} name="password" type={visible ? 'text' : 'password'}
          autoComplete={newPassword ? 'new-password' : 'current-password'} required
          aria-describedby={newPassword ? hint : undefined}
          value={value} onChange={(event) => onChange(event.target.value)} />
        <button type="button" className="auth-toggle" aria-controls={field}
          aria-label={visible ? 'Hide password' : 'Show password'} onClick={() => setVisible(!visible)}>
          {visible ? 'Hide' : 'Show'}
        </button>
      </div>
      {newPassword && <StrengthMeter id={hint} password={value} />}
    </div>
  );
}

export function Auth({ onDone }: { onDone: () => void }) {
  const [mode, setMode] = useState<'login' | 'signup'>('login');
  const [username, setUsername] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [remember, setRemember] = useState(true);
  const [agree, setAgree] = useState(false);
  const [error, setError] = useState('');
  const [created, setCreated] = useState(false);
  const [needsVerification, setNeedsVerification] = useState(false);
  const [resent, setResent] = useState(false);
  const [action, setAction] = useState<'submit' | 'suggest' | 'resend' | null>(null);
  const signingUp = mode === 'signup';

  function changeMode(next: typeof mode) {
    setMode(next);
    setError('');
    setNeedsVerification(false);
    setResent(false);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (action) return;
    setError('');
    setNeedsVerification(false);
    setResent(false);
    if (signingUp && strengthScore(password) < MIN_SCORE) {
      setError('Choose a password rated Good or Strong.');
      return;
    }
    setAction('submit');
    try {
      if (signingUp) {
        await api.signup(username, email, password, agree);
        setCreated(true);
        setPassword('');
      } else {
        await api.login(username, password, remember);
        onDone();
      }
    } catch (failure) {
      setNeedsVerification(failure instanceof api.ApiError && failure.response?.code === 'unverified');
      setError(errorMessage(failure, signingUp ? 'Could not create the account. Try again.' : 'Could not log in. Try again.'));
    } finally {
      setAction(null);
    }
  }

  async function suggest() {
    setAction('suggest');
    setError('');
    try {
      const result = await api.suggestPassphrase();
      setPassword(result.passphrase);
    } catch (failure) {
      setError(errorMessage(failure, 'Could not suggest a password. Try again.'));
    } finally {
      setAction(null);
    }
  }

  async function resend(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (action) return;
    setAction('resend');
    setError('');
    setResent(false);
    try {
      await api.resendVerification(email);
      setResent(true);
    } catch (failure) {
      setError(errorMessage(failure, 'Could not send the link. Try again.'));
    } finally {
      setAction(null);
    }
  }

  if (created && signingUp) {
    return (
      <AuthLayout title="Check your inbox"
        intro={<>We sent a verification link to <strong>{email}</strong>. Open it to activate your account, then log in.</>}>
        <button type="button" className="auth-primary" onClick={() => { setCreated(false); changeMode('login'); }}>
          Back to log in
        </button>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout title={signingUp ? 'Create your account' : 'Welcome back'}
      intro={signingUp ? 'Start turning handwritten pages into editable text.' : 'Log in to open your documents and transcripts.'}>
      <div className="auth-switch" role="group" aria-label="Account access">
        <button type="button" aria-pressed={!signingUp} disabled={!!action} onClick={() => changeMode('login')}>Log in</button>
        <button type="button" aria-pressed={signingUp} disabled={!!action} onClick={() => changeMode('signup')}>Sign up</button>
      </div>
      <form className="auth-form" onSubmit={submit}>
        <div className="auth-field">
          <label htmlFor="auth-username">Username</label>
          <input id="auth-username" name="username" autoComplete="username" autoCapitalize="none"
            required value={username} onChange={(event) => setUsername(event.target.value)} />
        </div>
        {signingUp && (
          <div className="auth-field">
            <label htmlFor="auth-email">Email address</label>
            <input id="auth-email" name="email" type="email" autoComplete="email" required
              value={email} onChange={(event) => setEmail(event.target.value)} />
          </div>
        )}
        <PasswordField key={mode} value={password} onChange={setPassword} newPassword={signingUp}
          action={signingUp && (
            <button type="button" className="auth-link" disabled={!!action} onClick={suggest}>
              {action === 'suggest' ? 'Suggesting…' : 'Suggest a password'}
            </button>
          )} />
        {signingUp ? (
          <label className="auth-check">
            <input type="checkbox" checked={agree} required onChange={(event) => setAgree(event.target.checked)} />
            <span>I agree to the <a href="#/privacy" target="_blank" rel="noopener">Privacy Policy</a> and <a href="#/terms" target="_blank" rel="noopener">Terms of Service</a>.</span>
          </label>
        ) : (
          <div className="auth-options">
            <label className="auth-check">
              <input type="checkbox" checked={remember} onChange={(event) => setRemember(event.target.checked)} />
              <span>Keep me signed in</span>
            </label>
            <a href="#/forgot">Forgot password?</a>
          </div>
        )}
        <button className="auth-primary" type="submit" disabled={!!action}>
          {signingUp
            ? (action === 'submit' ? 'Creating account…' : 'Create account')
            : (action === 'submit' ? 'Logging in…' : 'Log in')}
        </button>
      </form>
      <AuthError>{error}</AuthError>
      {needsVerification && (
        <form className="auth-form auth-resend" onSubmit={resend}>
          <div className="auth-field">
            <label htmlFor="auth-resend">Your account email</label>
            <input id="auth-resend" name="email" type="email" autoComplete="email" required
              value={email} onChange={(event) => setEmail(event.target.value)} />
          </div>
          <button type="submit" className="auth-primary auth-secondary" disabled={!!action}>
            {action === 'resend' ? 'Sending…' : 'Resend verification link'}
          </button>
          {resent && <p className="auth-message auth-success" role="status">If the account is awaiting verification, a new link is on its way.</p>}
        </form>
      )}
    </AuthLayout>
  );
}

export function Forgot({ onBack }: { onBack: () => void }) {
  const [email, setEmail] = useState('');
  const [done, setDone] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setError('');
    setBusy(true);
    try {
      await api.requestReset(email);
      setDone(true);
    } catch (failure) {
      setError(errorMessage(failure, 'Could not send a reset link. Try again.'));
    } finally {
      setBusy(false);
    }
  }
  if (done) return (
    <AuthLayout title="Check your inbox"
      intro="If that address is registered, we’ll email you a link to reset your password. Check your spam folder if it doesn’t arrive.">
      <button type="button" className="auth-primary" onClick={onBack}>Back to log in</button>
    </AuthLayout>
  );
  return (
    <AuthLayout title="Forgot your password?" intro="Enter your account email and we’ll send you a one-time password reset link.">
      <form className="auth-form" onSubmit={submit}>
        <div className="auth-field">
          <label htmlFor="auth-reset-email">Email address</label>
          <input id="auth-reset-email" name="email" type="email" autoComplete="email" required
            value={email} onChange={(event) => setEmail(event.target.value)} />
        </div>
        <button className="auth-primary" type="submit" disabled={busy}>{busy ? 'Sending…' : 'Send reset link'}</button>
      </form>
      <AuthError>{error}</AuthError>
      <button type="button" className="auth-link auth-back" onClick={onBack}>Back to log in</button>
    </AuthLayout>
  );
}

export function Reset({ uid, token, onDone }: { uid: string; token: string; onDone: () => void }) {
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    if (strengthScore(password) < MIN_SCORE) {
      setError('Choose a password rated Good or Strong.');
      return;
    }
    setError('');
    setBusy(true);
    try {
      await api.confirmReset(uid, token, password);
      setDone(true);
      setPassword('');
    } catch (failure) {
      setError(errorMessage(failure, 'Could not update your password. Try again.'));
    } finally {
      setBusy(false);
    }
  }
  if (done) return (
    <AuthLayout title="Password updated" intro="You can now log in with your new password.">
      <button type="button" className="auth-primary" onClick={onDone}>Back to log in</button>
    </AuthLayout>
  );
  return (
    <AuthLayout title="Choose a new password">
      <form className="auth-form" onSubmit={submit}>
        <PasswordField value={password} onChange={setPassword} newPassword label="New password" />
        <button type="submit" className="auth-primary" disabled={busy}>{busy ? 'Updating…' : 'Update password'}</button>
      </form>
      <AuthError>{error}</AuthError>
    </AuthLayout>
  );
}

export function Verify({ uid, token, onDone, signedIn }: { uid: string; token: string; onDone: () => void; signedIn: boolean }) {
  const [state, setState] = useState<'working' | 'ok' | 'bad'>('working');
  const [error, setError] = useState('');
  useEffect(() => {
    let current = true;
    api.verifyEmail(uid, token).then(() => {
      if (current) setState('ok');
    }).catch((failure: unknown) => {
      if (!current) return;
      setError(errorMessage(failure, 'Could not verify your email. Try opening the link again.'));
      setState('bad');
    });
    return () => { current = false; };
  }, [uid, token]);
  if (state === 'ok') return (
    <AuthLayout title="Email verified" intro="Your account is active.">
      <button type="button" className="auth-primary" onClick={onDone}>{signedIn ? 'Continue to documents' : 'Continue to log in'}</button>
    </AuthLayout>
  );
  return (
    <AuthLayout title="Email verification">
      {state === 'working' ? (
        <p className="auth-message auth-status" role="status"><span className="spin" aria-hidden="true" />Verifying your email…</p>
      ) : (
        <>
          <AuthError>{error}</AuthError>
          <button type="button" className="auth-primary auth-secondary" onClick={onDone}>{signedIn ? 'Back to documents' : 'Back to log in'}</button>
        </>
      )}
    </AuthLayout>
  );
}
