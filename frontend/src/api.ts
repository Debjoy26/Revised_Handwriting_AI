const API_BASE = (import.meta as any).env?.VITE_API_BASE || '';

export async function uploadDocument(files: File[]): Promise<string> {
  const fd = new FormData();
  for (const f of files) fd.append('files', f, f.name);
  const res = await fetch(API_BASE + '/api/documents/', { method: 'POST', body: fd, credentials: 'include' });
  if (!res.ok) throw new Error('upload ' + res.status);
  const data = await res.json();
  return data.id as string;
}

export async function fetchDocument(id: string): Promise<any> {
  const res = await fetch(API_BASE + '/api/documents/' + encodeURIComponent(id) + '/', { credentials: 'include' });
  if (!res.ok) throw new Error('fetch ' + res.status);
  return res.json();
}
