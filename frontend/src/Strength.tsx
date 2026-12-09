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

export function StrengthMeter({ password }: { password: string }) {
  const score = strengthScore(password);
  const pct = [6, 22, 45, 72, 100][score];
  const color = ['#c00', '#e60', '#ca0', '#4a0', '#080'][score];
  if (!password) return null;
  return (
    <div style={{ margin: '4px 0' }} aria-label={'strength: ' + STRENGTH_LABELS[score]}>
      <div style={{ background: '#eee', height: 8, width: 180 }}>
        <div style={{ background: color, height: 8, width: pct + '%' }} />
      </div>
      <small style={{ color }}>{STRENGTH_LABELS[score]}{score < MIN_SCORE ? ' — needs Good or better' : ''}</small>
    </div>
  );
}
