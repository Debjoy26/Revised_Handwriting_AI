/** Password strength meter. Mirrors backend/accounts/validators.py exactly;
 * the backend is the source of truth, this is live feedback only. */
export function strengthScore(pw: string): number {
  let s = 0;
  if (pw.length >= 8) s += 1;
  if (pw.length >= 12) s += 1;
  const n =
    (/[a-z]/.test(pw) ? 1 : 0) +
    (/[A-Z]/.test(pw) ? 1 : 0) +
    (/[0-9]/.test(pw) ? 1 : 0) +
    (/[^A-Za-z0-9]/.test(pw) ? 1 : 0);
  if (n >= 3) s += 1;
  if (pw.length >= 16 && n >= 3) s += 1;
  if (pw.length < 8 || n <= 1) s = Math.min(s, 1);
  return Math.min(s, 4);
}

export const STRENGTH_LABELS = ['Too weak', 'Weak', 'Fair', 'Good', 'Strong'];
export const MIN_SCORE = 3;

export function StrengthMeter({ id, password }: { id: string; password: string }) {
  const score = strengthScore(password);
  return (
    <div id={id} className="auth-strength" data-score={score}>
      <div className="auth-strength-bar" aria-hidden="true">
        {[1, 2, 3, 4].map((step) => <span key={step} className={step <= score ? 'filled' : undefined} />)}
      </div>
      <span>{password ? `Password strength: ${STRENGTH_LABELS[score]}` : 'Use a mix of characters or a long passphrase.'}</span>
      {password && score < MIN_SCORE && <span>Good or Strong required.</span>}
    </div>
  );
}
