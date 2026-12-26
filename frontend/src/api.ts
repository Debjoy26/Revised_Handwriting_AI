const API_BASE = (import.meta as any).env?.VITE_API_BASE || '';

export class ApiError extends Error {
  status: number;
  retryAfter?: number;
  constructor(message: string, status: number, retryAfter?: number, readonly response?: Record<string, unknown>) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.retryAfter = retryAfter;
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

function friendlyMessage(status: number, body: any, fallback: string, retryAfter?: number): string {
  if (status === 429) {
    const when = retryAfter !== undefined ? ` — retry in ${retryAfter}s` : '';
    return `Quota exceeded${when}. Your work is safe; please wait a moment and try again (no auto-retry).`;
  }
  if (typeof body?.detail === 'string') return `${fallback} (${status}): ${body.detail}`;
  return `${fallback} (${status})`;
}

async function throwHttp(res: Response, fallback: string): Promise<never> {
  let body: any = null;
  try { body = await res.json(); } catch { /* non-JSON body */ }
  const retryAfter = res.status === 429 ? retryAfterSeconds(res, body) : undefined;
  throw new ApiError(friendlyMessage(res.status, body, fallback, retryAfter), res.status, retryAfter, body);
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
  const res = await fetch(API_BASE + path, {
    ...init,
    credentials: 'include',
    headers: { 'X-CSRFToken': t, ...(init.headers || {}) },
  });
  if (!res.ok) return throwHttp(res, path);
  const ct = res.headers.get('content-type') || '';
  return ct.includes('json') ? res.json() : res.text();
}

async function get(path: string): Promise<any> {
  const res = await fetch(API_BASE + path, { credentials: 'include' });
  if (res.status === 403) throw new ApiError('forbidden — please log in again', 403);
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
    if (String(e.message).includes('409') && confirm('Preparation change discards this page\u2019s results. The transcript keeps your edits. Continue?')) {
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

export const listDocuments = () => get('/api/documents/');

export async function uploadDocument(files: File[]): Promise<{ id: string; skipped?: { name: string; reason: string }[] }> {
  const t = await csrfToken();
  const fd = new FormData();
  for (const f of files) fd.append('files', f, f.name);
  const res = await fetch(API_BASE + '/api/documents/', { method: 'POST', body: fd, credentials: 'include', headers: { 'X-CSRFToken': t } });
  if (!res.ok) {
    let why = 'upload ' + res.status;
    try {
      const body = await res.json();
      const parts: string[] = [];
      if (Array.isArray(body?.skipped)) for (const s of body.skipped) parts.push(`${s.name}: ${s.reason}`);
      const nf = (body as any)?.non_field_errors;
      if (Array.isArray(nf)) parts.push(...nf);
      else if (typeof body?.detail === 'string') parts.push(body.detail);
      if (parts.length) why = parts.join('; ');
    } catch { /* keep status fallback */ }
    const retryAfter = res.status === 429 ? retryAfterSeconds(res, null) : undefined;
    if (res.status === 429) why = friendlyMessage(res.status, null, 'Upload failed', retryAfter);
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
    if (String(e.message).includes('409') && confirm(what + ' Continue?')) {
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
      if (e?.status === 404) throw new Error('Job not found (or belongs to another account).');
      await new Promise((r) => setTimeout(r, 5000));
      continue;
    }
    opts?.onUpdate?.(j);
    if (j.status === 'done') return j.result || {};
    if (j.status === 'failed' || j.status === 'cancelled') throw new Error(j.error || 'Background job failed');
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

export const getIdentity = () => get('/api/identity/');

export const setExpected = (id: string, expected_text: string) =>
  mut('/api/pages/' + encodeURIComponent(id) + '/', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ expected_text }) });

export const getEval = (docId: string) => get('/api/documents/' + encodeURIComponent(docId) + '/eval/');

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

export async function downloadExport(id: string, fmt: 'json' | 'csv' | 'txt', labels = false): Promise<void> {
  const t = await csrfToken();
  const res = await fetch(API_BASE + '/api/documents/' + encodeURIComponent(id) + '/export/?as=' + fmt + (labels ? '&labels=1' : ''),
    { credentials: 'include', headers: { 'X-CSRFToken': t } });
  if (!res.ok) throw new Error('export ' + res.status);
  const blob = await res.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'document-' + id.slice(0, 8) + '.' + fmt;
  a.click();
  URL.revokeObjectURL(a.href);
}
