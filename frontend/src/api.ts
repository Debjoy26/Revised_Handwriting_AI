const API_BASE = (import.meta as any).env?.VITE_API_BASE || '';

export class ApiError extends Error {
  status: number;
  retryAfter?: number;
  requestId?: string;
  constructor(message: string, status: number, retryAfter?: number, readonly response?: Record<string, unknown>, requestId?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.retryAfter = retryAfter;
    this.requestId = requestId;
  }
}

function retryAfterSeconds(res: Response, body: any): number | undefined {
  const h = res.headers.get('Retry-After');
  if (h) {
    const n = parseInt(h, 10);
    if (Number.isFinite(n) && n >= 0) return n;
  }
  if (typeof body?.detail === 'string') {
    const m = body.detail.match(/(\d+)\s*seconds?/);
    if (m) return parseInt(m[1], 10);
  }
  return undefined;
}

function friendlyMessage(status: number, _body: any, _fallback: string, retryAfter?: number): string {
  if (status === 429) {
    return retryAfter !== undefined
      ? `You're doing that a little too quickly. Please wait ${retryAfter} seconds and try again.`
      : "You're doing that a little too quickly. Please wait a moment and try again.";
  }
  if (status === 401) return 'Please log in again to continue.';
  if (status === 403) return 'You do not have permission to do that.';
  if (status === 404) return "We couldn't find that. It may have been removed.";
  if (status === 409) return 'This item has changed since you opened it. Please refresh and try again.';
  if (status === 413) return 'That file is too large. Please choose a smaller file or lower resolution.';
  if (status === 400) return 'Please check your input or selection and try again.';
  return 'Something went wrong on our end. Please try again in a moment.';
}

/** User-safe error string: never exposes HTTP codes, [ref] ids, stack/worker text or raw URLs. */
export function friendlyErrorMessage(error: unknown, fallback?: string): string {
  const e: any = error;
  if (e?.jobFailed) return fallback || "That task didn't finish. Please try again — your transcript is unchanged.";
  if (e?.isTimeout) return 'This is taking a little longer than expected. Please wait a moment and try again.';
  if (e instanceof ApiError) {
    if (e.status === 400 || e.status >= 500 || !e.status) return fallback || friendlyMessage(e.status, null, '');
    return friendlyMessage(e.status, null, '');
  }
  return fallback || 'We could not complete that right now. Please check your connection and try again.';
}

async function throwHttp(res: Response, fallback: string): Promise<never> {
  let body: any = null;
  try { body = await res.json(); } catch { /* non-JSON body */ }
  const retryAfter = res.status === 429 ? retryAfterSeconds(res, body) : undefined;
  const reqId = res.headers.get('x-request-id') || undefined;
  // Keep requestId on the error object for internal tracing, never show it in UI strings.
  throw new ApiError(friendlyMessage(res.status, body, fallback, retryAfter), res.status, retryAfter, body, reqId);
}

function newIdemKey(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  } catch { /* fallback */ }
  return 'k-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 12);
}

function fetchWithTimeout(url: string, init: RequestInit, timeoutMs: number): Promise<Response> {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeoutMs);
  return fetch(url, { ...init, signal: ctl.signal })
    .catch((e: any) => {
      if (e?.name === 'AbortError') {
        const err: any = new Error('Request timed out — server did not respond in time. Please check and retry.');
        err.isTimeout = true;
        throw err;
      }
      throw e;
    })
    .finally(() => clearTimeout(timer));
}

function getCookie(name: string): string {
  const m = document.cookie.match(new RegExp('(^| )' + name + '=([^;]+)'));
  return m ? decodeURIComponent(m[2]) : '';
}

async function csrfToken(): Promise<string> {
  let t = getCookie('csrftoken');
  if (!t) {
    await fetch(API_BASE + '/api/csrf/', { credentials: 'include' });
    t = getCookie('csrftoken');
  }
  return t;
}

async function mut(path: string, init: RequestInit = {}): Promise<any> {
  const t = await csrfToken();
  const method = (init.method || 'POST').toUpperCase();
  const headers: Record<string, string> = {
    'X-CSRFToken': t,
    ...((init.headers || {}) as Record<string, string>),
  };
  // Idempotency-Key on every POST: retries reuse the same key so the server never
  // creates duplicate documents or duplicate jobs from a flaky network retry.
  const idem = headers['Idempotency-Key'] || (method === 'POST' ? newIdemKey() : undefined);
  if (idem) headers['Idempotency-Key'] = idem;
  const reqInit: RequestInit = { ...init, method, credentials: 'include', headers };

  let res: Response;
  try {
    res = await fetchWithTimeout(API_BASE + path, reqInit, 30_000);
  } catch (e: any) {
    // Retry ONCE only on immediate connection failure (not timeout — server may
    // still be processing the first request under this Idempotency-Key).
    if (method === 'POST' && idem && !e?.isTimeout) {
      await new Promise((r) => setTimeout(r, 800));
      res = await fetchWithTimeout(API_BASE + path, reqInit, 30_000);
    } else {
      throw e;
    }
  }
  if (!res.ok) return throwHttp(res, path);
  const ct = res.headers.get('content-type') || '';
  return ct.includes('json') ? res.json() : res.text();
}

async function get(path: string): Promise<any> {
  const res = await fetchWithTimeout(API_BASE + path, { credentials: 'include' }, 30_000);
  if (res.status === 403) throw new ApiError(friendlyMessage(403, null, ''), 403);
  if (!res.ok) return throwHttp(res, path);
  return res.json();
}

export const apiBase = API_BASE;
export const imageUrl = (p: string) => (p.startsWith('http') ? p : API_BASE + p);
export const workingImageUrl = (id: string, rev: number = 0) =>
  API_BASE + '/api/pages/' + encodeURIComponent(id) + '/working-image/?r=' + rev;

export async function updatePrep(id: string, body: any): Promise<any> {
  try {
    return await mut('/api/pages/' + encodeURIComponent(id) + '/prep/', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  } catch (e: any) {
    if (e?.status === 409 && confirm('Preparation change discards this page\u2019s results. The transcript keeps your edits. Continue?')) {
      return mut('/api/pages/' + encodeURIComponent(id) + '/prep/', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...body, confirm: true }) });
    }
    throw e;
  }
}

export const signup = (u: string, e: string, p: string, accept_terms = true) =>
  mut('/api/signup/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username: u, email: e, password: p, accept_terms }) });
export const login = (u: string, p: string, remember = true) =>
  mut('/api/login/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username: u, password: p, remember }) });
export const logout = () => mut('/api/logout/', { method: 'POST' });
export const suggestPassphrase = () => get('/api/password/suggest/');
export const requestReset = (email: string) =>
  mut('/api/password/reset/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email }) });
export const confirmReset = (uid: string, token: string, new_password: string) =>
  mut('/api/password/reset/confirm/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ uid, token, new_password }) });
export const verifyEmail = (uid: string, token: string) =>
  mut('/api/verify-email/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ uid, token }) });
export const resendVerification = (email: string) =>
  mut('/api/verify-email/resend/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email }) });

export const listDocuments = (params?: { page?: number; q?: string }) => {
  const qs = new URLSearchParams();
  if (params?.page && params.page > 1) qs.set('page', String(params.page));
  if (params?.q && params.q.trim()) qs.set('q', params.q.trim());
  const s = qs.toString();
  return get('/api/documents/' + (s ? '?' + s : ''));
};

export async function uploadDocument(files: File[]): Promise<{ id: string; skipped?: { name: string; reason: string }[] }> {
  const t = await csrfToken();
  const fd = new FormData();
  for (const f of files) fd.append('files', f, f.name);
  const res = await fetchWithTimeout(API_BASE + '/api/documents/', {
    method: 'POST', body: fd, credentials: 'include',
    headers: { 'X-CSRFToken': t, 'Idempotency-Key': newIdemKey() },
  }, 120_000); // large PDF/image uploads get 2 min client timeout
  if (!res.ok) {
    let why = friendlyMessage(res.status, null, 'Upload failed');
    let body: any = null;
    try { body = await res.json(); } catch { /* non-JSON body */ }
    const parts: string[] = [];
    if (res.status < 500 && Array.isArray(body?.skipped)) {
      for (const s of body.skipped) parts.push(`${s.name}: ${s.reason}`);
    }
    if (parts.length) why = parts.join('; ');
    const retryAfter = res.status === 429 ? retryAfterSeconds(res, null) : undefined;
    if (res.status === 429) why = friendlyMessage(res.status, null, '', retryAfter);
    throw new ApiError(why, res.status, retryAfter);
  }
  const data = await res.json();
  return data as { id: string; skipped?: { name: string; reason: string }[] };
}

export const fetchDocument = (id: string) => get('/api/documents/' + encodeURIComponent(id) + '/');

export const updatePage = (id: string, edited_text: string) =>
  mut('/api/pages/' + encodeURIComponent(id) + '/', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ edited_text }) });

export const restorePage = (id: string) =>
  mut('/api/pages/' + encodeURIComponent(id) + '/restore/', { method: 'PATCH' });

async function confirmable(path: string, body: any, what: string): Promise<any> {
  try {
    return await mut(path, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  } catch (e: any) {
    if (e?.status === 409 && confirm(what + ' Continue?')) {
      return mut(path, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...body, confirm: true }) });
    }
    throw e;
  }
}

export const reextractPage = (id: string) =>
  confirmable('/api/pages/' + encodeURIComponent(id) + '/reextract/', {}, 'Re-extract replaces this page\u2019s results. The transcript keeps your edits.');

export const deleteDocument = (id: string) =>
  mut('/api/documents/' + encodeURIComponent(id) + '/delete/', { method: 'DELETE' });

export const deletePage = (id: string) =>
  mut('/api/pages/' + encodeURIComponent(id) + '/delete/', { method: 'DELETE' });

export const movePage = (docId: string, pageId: string, direction: 'up' | 'down') =>
  mut('/api/documents/' + encodeURIComponent(docId) + '/move/', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ page_id: pageId, direction }) });

export const recognizeRect = (id: string, kind: 'selection' | 'line', rect: number[]) =>
  mut('/api/pages/' + encodeURIComponent(id) + '/recognize/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind, rect }) });

export const regionCropUrl = (id: string, idx: number, rev = 0) =>
  API_BASE + '/api/pages/' + encodeURIComponent(id) + '/regions/' + idx + '/crop/?r=' + rev;

export const regionReread = (id: string, idx: number) =>
  mut('/api/pages/' + encodeURIComponent(id) + '/regions/' + idx + '/reread/', { method: 'POST' });

export const ignoreRegion = (id: string, idx: number, ignore = true) =>
  mut('/api/pages/' + encodeURIComponent(id) + '/regions/' + idx + '/ignore/', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ignore }),
  });

export const regionRereadAll = (id: string) =>
  mut('/api/pages/' + encodeURIComponent(id) + '/reread-all/', { method: 'POST' });

export const getJob = (jobId: string) => get('/api/jobs/' + encodeURIComponent(jobId) + '/');

export const jobsBatchStatus = (jobIds: string[]) =>
  mut('/api/jobs/status/', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ job_ids: jobIds }),
  });

/** Poll a background job until done/failed. Transient network errors retry gently. */
export async function pollJob(jobId: string, opts?: { intervalMs?: number; timeoutMs?: number; onUpdate?: (j: any) => void; signal?: AbortSignal }): Promise<any> {
  const interval = opts?.intervalMs ?? 2500;
  const timeout = opts?.timeoutMs ?? 20 * 60 * 1000;
  const start = Date.now();
  while (true) {
    if (opts?.signal?.aborted) throw new DOMException('Aborted', 'AbortError');
    let j: any = null;
    try {
      j = await getJob(jobId);
    } catch (e: any) {
      if (e?.status === 404) {
        const nf: any = new Error('not found'); nf.status = 404; throw nf;
      }
      await new Promise((r) => setTimeout(r, 5000));
      continue;
    }
    opts?.onUpdate?.(j);
    if (j.status === 'done') return j.result || {};
    if (j.status === 'failed' || j.status === 'cancelled') {
      const err: any = new Error('job failed');
      err.jobFailed = true;
      throw err;
    }
    if (Date.now() - start > timeout) {
      throw new Error('Still running in the background — its result will be saved automatically.');
    }
    await new Promise((r) => setTimeout(r, interval));
  }
}

export const addPageRegion = (id: string, rect: number[], kind: 'line' | 'selection', caret?: number) =>
  mut('/api/pages/' + encodeURIComponent(id) + '/regions/add/', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rect, kind, caret }),
  });

export const spellingCheck = (text: string, language: string) =>
  mut('/api/spelling/check/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text, language }) });

export const spellingRegionCheck = (text: string, language: string, max = 8) =>
  mut('/api/spelling/region/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text, language, max }) });

export const spellingSuggest = (token: string, language: string, max = 8) =>
  get('/api/spelling/suggest/?token=' + encodeURIComponent(token) + '&language=' + encodeURIComponent(language) + '&max=' + max);

export const spellingWords = () => get('/api/spelling/words/');
export const spellingAddWord = (word: string) =>
  mut('/api/spelling/words/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ word }) });
export const spellingRemoveWord = (word: string) =>
  mut('/api/spelling/words/', { method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ word }) });

export const getMe = () => get('/api/me/');
export const deleteMe = () => mut('/api/me/', { method: 'DELETE' });
export const patchMe = (body: any) =>
  mut('/api/me/', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

export async function downloadExport(id: string, fmt: 'json' | 'csv' | 'txt' | 'pdf', labels = false): Promise<void> {
  const t = await csrfToken();
  const res = await fetch(API_BASE + '/api/documents/' + encodeURIComponent(id) + '/export/?as=' + fmt + (labels ? '&labels=1' : ''),
    { credentials: 'include', headers: { 'X-CSRFToken': t } });
  if (!res.ok) throw new ApiError(friendlyMessage(res.status, null, ''), res.status);
  const blob = await res.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'document-' + id.slice(0, 8) + '.' + fmt;
  a.click();
  URL.revokeObjectURL(a.href);
}
