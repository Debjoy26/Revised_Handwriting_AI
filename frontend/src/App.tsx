import React, { useEffect, useState } from 'react';
import './auth.css';
import * as api from './api';
import { NotFound, Privacy, Terms } from './Legal';
import { RegionSpelling, SpellingPanel, SpellingPrefs } from './Spelling';
import { computeRegionSpans, replaceInSpan, shiftSpans, applyServerDelta, type Span } from './regionSpans';
import { Auth, Forgot, Reset, Verify } from './Auth';
import { Documents } from './Documents';
import { AccountPanel, DocumentStatus, Workspace, type AccountActions } from './Workspace';

type View = { name: 'auth' } | { name: 'list' } | { name: 'detail'; id: string; uploadNotice?: string } | { name: 'account' } | { name: 'forgot' } | { name: 'reset'; uid: string; token: string } | { name: 'verify'; uid: string; token: string } | { name: 'privacy' } | { name: 'terms' } | { name: 'notfound' };

function parseHash(): View | null {
  const h = window.location.hash;
  if (h === '#/privacy') return { name: 'privacy' };
  if (h === '#/terms') return { name: 'terms' };
  for (const [prefix, name] of [['#/reset', 'reset'], ['#/verify', 'verify']] as const) {
    if (h.startsWith(prefix)) {
      const q = new URLSearchParams(h.slice(prefix.length));
      if (q.get('uid') && q.get('token')) return { name, uid: q.get('uid')!, token: q.get('token')! } as View;
      return { name: 'notfound' };
    }
  }
  if (h === '#/forgot') return { name: 'forgot' };
  if (h === '#/account') return { name: 'account' };
  if (h && h !== '#' && h !== '#/') return { name: 'notfound' };
  return null;
}

function PageCard({ page, docId, onPrep, onPages, onDirty, dirty, spellLang, spellOn, spellTick }: {
  page: any;
  docId: string;
  onPrep: () => void;
  onPages: () => void;
  onDirty: (id: string, dirty: boolean) => void;
  dirty: boolean;
  spellLang: string;
  spellOn: boolean;
  spellTick: number;
}) {
  const [text, setText] = useState(page.edited_text || '');
  const [textRev, setTextRev] = useState(0);
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState('');
  const [rev, setRev] = useState(0);
  const [fine, setFine] = useState(0);
  const [cropMode, setCropMode] = useState(false);
  const [drag, setDrag] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null);
  const [selIdx, setSelIdx] = useState<number | null>(null);
  const [selResult, setSelResult] = useState<any>(null);
  const [rereadingIdxs, setRereadingIdxs] = useState<number[]>([]);
  const [bgNotice, setBgNotice] = useState('');
  const [allProgress, setAllProgress] = useState<string | null>(null);
  const [rereadingAll, setRereadingAll] = useState(false);
  const [nat, setNat] = useState({ w: 0, h: 0 });
  const [localRegions, setLocalRegions] = useState<any[]>(page.regions || []);
  const [cropRev, setCropRev] = useState(0);
  const [addingRegion, setAddingRegion] = useState(false);
  const [ignoreBusy, setIgnoreBusy] = useState(false);
  const imgRef = React.useRef<HTMLImageElement>(null);
  const areaRef = React.useRef<HTMLTextAreaElement>(null);
  const abortRef = React.useRef<AbortController | null>(null);
  if (!abortRef.current) abortRef.current = new AbortController();
  useEffect(() => {
    const ctl = new AbortController();
    abortRef.current = ctl;
    return () => ctl.abort();
  }, [page.id]);
  const prep = page.prep || {};
  const baseRegions: any[] = localRegions;
  const regions: any[] = localRegions;
  useEffect(() => {
    // Keep any locally-arrived llmText that an older in-flight refresh doesn't have yet.
    setLocalRegions((prev) => (page.regions || []).map((r: any, i: number) =>
      (prev[i] && prev[i].llmText && !r.llmText ? { ...r, llmText: prev[i].llmText, llmSource: prev[i].llmSource } : r)
    ));
  }, [page.regions]);
  const textRef = React.useRef(text);
  const spansRef = React.useRef<Span[]>(computeRegionSpans(text, baseRegions.map((r) => String(r?.text || ''))));
  useEffect(() => {
    if (!dirty) {
      const next = page.edited_text || '';
      spansRef.current = computeRegionSpans(next, (page.regions || []).map((r: any) => String(r?.text || '')));
      textRef.current = next;
      setText(next);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [page.edited_text, page.id, page.raw_text]);
  useEffect(() => {
    setFine(Number(prep.fineDegrees || 0));
    setSelIdx(null);
    setSelResult(null);
    setNat({ w: 0, h: 0 });
    setRev((r) => r + 1);
  }, [JSON.stringify(prep)]);
  function markDirty(v: string) {
    spansRef.current = shiftSpans(spansRef.current, textRef.current, v);
    textRef.current = v;
    setText(v); setSaved(false); onDirty(page.id, true);
  }
  async function save() {
    if (saving) return;
    setErr('');
    setSaving(true);
    try {
      await api.updatePage(page.id, text);
      setSaved(true);
      setTextRev((r) => r + 1);
      onDirty(page.id, false);
      onPages(); // refresh the document so Combined/Export see the saved text
    } catch (e: any) {
      setErr(api.friendlyErrorMessage(e, 'We could not save your changes. Please try again.'));
    } finally {
      setSaving(false);
    }
  }
  async function restoreRaw() {
    if (saving || !confirm('Restore original OCR text? This replaces your transcript edits and clears any ignored regions.')) return;
    setErr('');
    setSaving(true);
    try {
      const p = await api.restorePage(page.id);
      const restored = p.edited_text || '';
      spansRef.current = computeRegionSpans(restored, (p.regions || baseRegions).map((r: any) => String(r?.text || '')));
      textRef.current = restored;
      setText(restored);
      setSaved(true);
      setTextRev((r) => r + 1);
      onDirty(page.id, false);
      onPages(); // refresh the document so Combined/Export see the restored text
    } catch (e: any) {
      setErr(api.friendlyErrorMessage(e, 'We could not restore the original text. Please try again.'));
    } finally {
      setSaving(false);
    }
  }
  async function setRegionIgnoredAt(serverIdx: number, ignore: boolean) {
    if (ignoreBusy) return;
    setIgnoreBusy(true);
    setErr('');
    const baseText = page.edited_text || '';
    const prevLocalText = textRef.current;
    try {
      const updated = await api.ignoreRegion(page.id, serverIdx, ignore);
      const regs = updated.regions || [];
      const serverText = updated.edited_text || '';
      const userTypedMeanwhile = textRef.current !== prevLocalText;
      const hasUnsaved = userTypedMeanwhile || dirty;
      const merged = applyServerDelta(baseText, serverText, textRef.current);
      spansRef.current = computeRegionSpans(merged, regs.map((r: any) => String(r?.text || '')));
      textRef.current = merged;
      setText(merged);
      setSaved(!hasUnsaved);
      onDirty(page.id, hasUnsaved);
      setLocalRegions(regs);
      setTextRev((r) => r + 1);
      setCropRev((r) => r + 1);
      if (ignore && selIdx === serverIdx) setSelIdx(null);
      if (!hasUnsaved) onPages();
    } catch (e: any) {
      setErr(api.friendlyErrorMessage(e, ignore
        ? 'We could not ignore that region. Please try again.'
        : 'We could not restore that region. Please try again.'));
    } finally {
      setIgnoreBusy(false);
    }
  }
  async function reextract() {
    setErr('');
    try {
      await api.reextractPage(page.id);
      setSelIdx(null);
      onPrep();
    } catch (e: any) {
      if (e?.status !== 409) setErr(api.friendlyErrorMessage(e, 'We could not start re-extraction. Please try again.'));
    }
  }
  async function copyText(t: string) {
    try {
      await navigator.clipboard.writeText(t);
    } catch {
      setErr('Could not copy automatically — you can select the text and copy it manually.');
    }
  }
  function safeReplace(start: number, end: number, token: string, rep: string) {
    // Client-side SafeReplace: range must hold exactly the flagged token.
    if (text.slice(start, end) !== token) return;
    markDirty(text.slice(0, start) + rep + text.slice(end));
    setTextRev((r) => r + 1);
    setSelIdx(null);
  }
  function selectRange(start: number, end: number) {
    const el = areaRef.current;
    if (!el) return;
    el.focus();
    el.selectionStart = start;
    el.selectionEnd = end;
  }
  function insertAtCaret(t: string) {
    const el = areaRef.current;
    if (!el) { markDirty(text + t); return; }
    const s = el.selectionStart || 0, e = el.selectionEnd || 0;
    markDirty(text.slice(0, s) + t + text.slice(e));
    requestAnimationFrame(() => { el.focus(); el.selectionStart = el.selectionEnd = s + t.length; });
  }
  /** Replace EXACTLY region i's slice of the transcript. Spans are tracked
   * from raw layout and shifted on every edit, so duplicate words or earlier
   * replacements never cause a random/wrong occurrence to be replaced.
   * Never falls back to a stale caret — shows a message if truly unlocatable. */
  function replaceRegionInTranscript(i: number, t: string) {
    const rep = String(t ?? '').trim();
    const cur = textRef.current;
    const isValid = (sp?: Span) => !!sp && sp[0] >= 0 && sp[1] >= sp[0] && sp[1] <= cur.length;
    let span = spansRef.current[i];
    if (!isValid(span)) {
      span = computeRegionSpans(cur, regions.map((r) => String(r?.text || '')))[i];
    }
    if (!isValid(span)) {
      setErr('That region’s original text is no longer in the transcript. Nothing was changed — you can edit the transcript directly or click Restore raw text.');
      return;
    }
    const done = replaceInSpan(cur, span!, rep);
    if (!done) return;
    const shifted = shiftSpans(spansRef.current, cur, done.next);
    shifted[i] = done.span;
    spansRef.current = shifted;
    textRef.current = done.next;
    setText(done.next);
    setSaved(false);
    onDirty(page.id, true);
    setTextRev((r) => r + 1);
    setErr('');
    const s = done.span[0], e = done.span[1];
    const el = areaRef.current;
    requestAnimationFrame(() => { if (el) { el.focus(); el.selectionStart = s; el.selectionEnd = e; } });
  }
  /** Non-blocking single-region LLM re-read: returns to user in ~ms (202 + job_id),
   * polls in background, updates ONLY that region (matched by polygon so index
   * shifts from added regions never apply the result to the wrong line).
   * The user can keep editing or trigger other regions simultaneously. */
  async function rereadOneRegion(i: number) {
    const polyKey = JSON.stringify(regions[i]?.polygon || []);
    setRereadingIdxs((prev) => (prev.includes(i) ? prev : [...prev, i]));
    setErr('');
    try {
      const res = await api.regionReread(page.id, i);
      if (res?.job_id) {
        const out = await api.pollJob(res.job_id, { signal: abortRef.current?.signal });
        if (out?.region) {
          setLocalRegions((prev) => {
            const idx = prev.findIndex((r) => JSON.stringify(r?.polygon || []) === polyKey);
            const at = idx >= 0 ? idx : (i < prev.length ? i : -1);
            return at >= 0 ? prev.map((r, j) => (j === at ? { ...r, ...out.region } : r)) : prev;
          });
        }
      }
    } catch (e: any) {
      if (!String(e?.name).includes('Abort')) setErr(api.friendlyErrorMessage(e, 'We could not re-read this region. Please try again.'));
    } finally {
      setRereadingIdxs((prev) => prev.filter((x) => x !== i));
    }
  }
  /** Batch re-read in ONE enqueue call (1 quota unit) + ONE batched poll per tick.
   * Runs entirely in background; user keeps editing throughout. */
  async function rereadAllRegions() {
    setRereadingAll(true);
    setErr('');
    try {
      const polyByIndex: Record<number, string> = {};
      regions.forEach((r, idx) => { polyByIndex[idx] = JSON.stringify(r?.polygon || []); });
      const res = await api.regionRereadAll(page.id);
      const items: Array<{ job_id: string; index: number }> = res?.jobs || [];
      if (!items.length) return;
      setAllProgress(`Queued ${items.length} regions — processing in fair queue; you can keep editing…`);
      const pending = new Map<string, number>();
      items.forEach((it) => pending.set(it.job_id, it.index));
      const start = Date.now();
      while (pending.size > 0 && Date.now() - start < 30 * 60 * 1000 && !abortRef.current?.signal.aborted) {
        await new Promise((r) => setTimeout(r, 2500));
        let batch: any;
        try {
          batch = await api.jobsBatchStatus(Array.from(pending.keys()));
        } catch {
          continue; // transient network hiccup: retry next tick
        }
        const updates: Array<{ idx: number; poly: string; region: any }> = [];
        for (const j of batch?.jobs || []) {
          if (!pending.has(j.id)) continue;
          if (j.status === 'done') {
            const idx = pending.get(j.id)!;
            pending.delete(j.id);
            if (j.result?.region) updates.push({ idx, poly: polyByIndex[idx], region: j.result.region });
          } else if (j.status === 'failed' || j.status === 'cancelled') {
            pending.delete(j.id);
            setErr('Some regions could not be re-read right now. Please try again later.');
          }
        }
        if (updates.length) {
          setLocalRegions((prev) => {
            const next = prev.map((r) => ({ ...r }));
            for (const u of updates) {
              let at = next.findIndex((r) => JSON.stringify(r?.polygon || []) === u.poly);
              if (at < 0 && u.idx < next.length) at = u.idx;
              if (at >= 0) next[at] = { ...next[at], ...u.region };
            }
            return next;
          });
        }
        const doneCount = items.length - pending.size;
        setAllProgress(`Re-read ${doneCount} of ${items.length} regions… (keep editing freely)`);
      }
      } catch (e: any) {
        setErr(api.friendlyErrorMessage(e, 'We could not re-read the regions. Please try again.'));
      } finally {
        setRereadingAll(false);
      setAllProgress(null);
    }
  }
  async function turn(dir: 1 | 3) {
    setErr('');
    try {
      const cur = Number(prep.quarterTurnsCw || 0);
      await api.updatePrep(page.id, { quarterTurnsCw: (cur + dir) % 4, fineDegrees: Number(prep.fineDegrees || 0) });
      setSelIdx(null);
      onPrep();
    } catch (e: any) {
      if (e?.status !== 409) setErr(api.friendlyErrorMessage(e, 'We could not update the page. Please try again.'));
    }
  }
  async function applyStraighten() {
    setErr('');
    try {
      await api.updatePrep(page.id, { fineDegrees: fine });
      setSelIdx(null);
      onPrep();
    } catch (e: any) {
      if (e?.status !== 409) setErr(api.friendlyErrorMessage(e, 'We could not update the page. Please try again.'));
    }
  }
  async function reset() {
    setErr('');
    try {
      await api.updatePrep(page.id, { reset: true });
      setFine(0);
      setSelIdx(null);
      onPrep();
    } catch (e: any) {
      if (e?.status !== 409) setErr(api.friendlyErrorMessage(e, 'We could not update the page. Please try again.'));
    }
  }
  function pos(clientX: number, clientY: number) {
    const img = imgRef.current!;
    const r = img.getBoundingClientRect();
    const sx = img.naturalWidth / r.width;
    const sy = img.naturalHeight / r.height;
    return { x: Math.round((clientX - r.left) * sx), y: Math.round((clientY - r.top) * sy) };
  }
  // Pointer events unify mouse + touch and, with capture, keep firing even
  // when the pointer leaves the image mid-drag. Native image ghost-dragging
  // is disabled (draggable={false} + onDragStart) so it can't steal the gesture.
  function dragRect() {
    if (!drag) return null;
    const x0 = Math.min(drag.x0, drag.x1), y0 = Math.min(drag.y0, drag.y1);
    const x1 = Math.max(drag.x0, drag.x1), y1 = Math.max(drag.y0, drag.y1);
    if (x1 - x0 < 8 || y1 - y0 < 8) return null;
    return [x0, y0, x1, y1];
  }
  async function applyCrop() {
    const r = dragRect();
    if (!r) { setErr('Please draw a slightly larger box on the page.'); return; }
    setErr('');
    try {
      await api.updatePrep(page.id, { crop: r });
      setDrag(null);
      setCropMode(false);
      setSelIdx(null);
      onPrep();
    } catch (e: any) {
      if (e?.status !== 409) setErr(api.friendlyErrorMessage(e, 'We could not update the page. Please try again.'));
    }
  }
  async function recognize(kind: 'selection' | 'line') {
    const r = dragRect();
    if (!r) { setErr('Please draw a box on the image first (Select area).'); return; }
    setErr('');
    setSelResult({ kind, pending: true, text: 'Reading your selection in the background…', ms: 0 });
    try {
      const sub = await api.recognizeRect(page.id, kind, r);
      const out = await api.pollJob(sub.job_id, { signal: abortRef.current?.signal });
      setSelResult({ kind, ...out, pending: false });
    } catch (e: any) {
      setSelResult(null);
      setErr(api.friendlyErrorMessage(e, 'We could not read that area. Please try again.'));
    }
  }
  /** Recover OCR-missed handwriting WITHOUT cropping the page. Submits async job
   * (202), unlocks UI immediately, and when the worker finishes merges its text
   * insertion into the CURRENT transcript (preserving anything typed meanwhile). */
  async function addMissed(kind: 'line' | 'selection') {
    const r = dragRect();
    if (!r) { setErr('Please draw a box around the missed line first (Select area).'); return; }
    setAddingRegion(true);
    setErr('');
    const beforeText = textRef.current;
    try {
      const caret = areaRef.current ? areaRef.current.selectionStart : undefined;
      const sub = await api.addPageRegion(page.id, r, kind, caret);
      setAddingRegion(false); // UI unlocked immediately — user keeps working
      setDrag(null);
      setCropMode(false);
      setBgNotice(kind === 'line'
        ? 'Missed line queued for reading — you can keep editing. It will appear in its reading-order spot automatically.'
        : 'Area queued for reading — you can keep editing. New regions will attach automatically.');
      try {
        const out = await api.pollJob(sub.job_id, { signal: abortRef.current?.signal });
        const regs = out.regions || [];
        const prevText = textRef.current;
        const merged = applyServerDelta(beforeText, out.edited_text || '', prevText);
        const userTypedMeanwhile = prevText !== beforeText;
        setLocalRegions((prev) => {
          // Merge regions by polygon so concurrent local llmText updates survive.
          const prevByPoly = new Map(prev.map((r) => [JSON.stringify(r?.polygon || []), r]));
          return regs.map((rg: any) => {
            const old = prevByPoly.get(JSON.stringify(rg?.polygon || []));
            return old && old.llmText && !rg.llmText ? { ...rg, llmText: old.llmText, llmSource: old.llmSource } : rg;
          });
        });
        spansRef.current = shiftSpans(spansRef.current, prevText, merged);
        textRef.current = merged;
        setText(merged);
        setSaved(!userTypedMeanwhile);
        onDirty(page.id, userTypedMeanwhile);
        setTextRev((v) => v + 1);
        setCropRev((v) => v + 1);
        setSelResult(null);
        const firstIdx = out.index;
        if (firstIdx !== null && firstIdx !== undefined) {
          const targetPoly = JSON.stringify(regs[firstIdx]?.polygon || []);
          const at = regs.findIndex((x: any) => JSON.stringify(x?.polygon || []) === targetPoly);
          setSelIdx(at >= 0 ? at : firstIdx);
        }
        setBgNotice('');
        const addedText = out.indices?.length ? String(regs[out.indices[0]]?.text || '') : '';
        if (!addedText.trim()) {
          setErr('OCR found no text in that box. It was added as an empty region — click "Re-read with AI" on it, or draw a tighter box around the line and use "Add missed line".');
        }
        onPages();
      } catch (e: any) {
        setBgNotice('');
        setErr(api.friendlyErrorMessage(e, 'We could not add that region. Please try again.'));
      }
    } catch (e: any) {
      setErr(api.friendlyErrorMessage(e, 'We could not add that region. Please try again.'));
    } finally {
      setAddingRegion(false);
    }
  }
  async function showFullPage() {
    setErr('');
    try {
      await api.updatePrep(page.id, { crop: null, quarterTurnsCw: Number(prep.quarterTurnsCw || 0), fineDegrees: Number(prep.fineDegrees || 0) });
      setSelIdx(null);
      setDrag(null);
      onPrep();
    } catch (e: any) {
      if (e?.status !== 409) setErr(api.friendlyErrorMessage(e, 'We could not update the page. Please try again.'));
    }
  }
  async function moveDir(dir: 'up' | 'down') {
    setErr('');
    try {
      await api.movePage(docId, page.id, dir);
    } catch (e: any) {
      setErr(api.friendlyErrorMessage(e, 'We could not move that page. Please try again.'));
      return;
    }
    onPages();
  }
  async function removePage() {
    if (!confirm('Remove page ' + page.page_no + '? This deletes it immediately.')) return;
    setErr('');
    try {
      await api.deletePage(page.id);
    } catch (e: any) {
      setErr(api.friendlyErrorMessage(e, 'We could not remove that page. Please try again.'));
      return;
    }
    onDirty(page.id, false);
    onPages();
  }
  const visibleEntries = regions.map((r, i) => ({ r, i })).filter(({ r }) => !r?.ignored);
  const ignoredEntries = regions.map((r, i) => ({ r, i })).filter(({ r }) => !!r?.ignored);
  const selPos = selIdx !== null ? visibleEntries.findIndex((x) => x.i === selIdx) : -1;
  const sel = selPos >= 0 ? visibleEntries[selPos].r : null;
  const transcriptId = 'transcript-' + page.id;
  return (
    <section id={'page-' + page.page_no} className="review-page" aria-labelledby={'page-heading-' + page.id}>
      <header className="review-page-header">
        <div className="workspace-actions">
          <h2 id={'page-heading-' + page.id}>Page {page.page_no}</h2>
          <DocumentStatus status={page.status} />
        </div>
        <details className="workspace-menu">
          <summary className="workspace-button workspace-quiet">Page actions</summary>
          <div className="workspace-menu-items">
            <button type="button" onClick={reextract}>Re-extract page</button>
            <button type="button" onClick={() => moveDir('up')}>Move page up</button>
            <button type="button" onClick={() => moveDir('down')}>Move page down</button>
            <button type="button" className="is-danger" onClick={removePage}>Remove page</button>
          </div>
        </details>
      </header>
      {err && <p className="workspace-alert is-error" role="alert">{err}</p>}
      {bgNotice && <p className="workspace-alert is-warning" role="status">{bgNotice}</p>}
      <div className="review-panels">
        <div className="review-source">
          <h3>Page image</h3>
          <div className="review-image">
            <div className="review-image-frame">
              <img
                ref={imgRef}
                src={api.workingImageUrl(page.id, rev)}
                alt={`Working image of page ${page.page_no} (${page.status}, ${regions.length} regions)`}
                draggable={false}
                className={cropMode ? 'is-cropping' : undefined}
                onLoad={(e) => setNat({ w: (e.target as HTMLImageElement).naturalWidth, h: (e.target as HTMLImageElement).naturalHeight })}
                onDragStart={(e) => e.preventDefault()}
                onPointerDown={(e) => {
                  if (!cropMode) return;
                  try { (e.currentTarget as Element).setPointerCapture(e.pointerId); } catch { /* ignore */ }
                  const p = pos(e.clientX, e.clientY);
                  setDrag({ x0: p.x, y0: p.y, x1: p.x, y1: p.y });
                }}
                onPointerMove={(e) => {
                  if (!cropMode || !drag) return;
                  if (e.pointerType === 'mouse' && e.buttons !== 1) return;
                  const p = pos(e.clientX, e.clientY);
                  setDrag({ ...drag, x1: p.x, y1: p.y });
                }}
                onPointerUp={(e) => { if (cropMode && drag) { const p = pos(e.clientX, e.clientY); setDrag({ ...drag, x1: p.x, y1: p.y }); } }}
                onPointerCancel={() => { if (cropMode) setDrag(null); }}
                onClick={() => { if (!cropMode) setSelIdx(null); }}
              />
              {nat.w > 0 && (
                <svg viewBox={`0 0 ${nat.w} ${nat.h}`} className="review-regions-overlay" aria-hidden="true">
                  {visibleEntries.map(({ r: rg, i }) => (
                    <polygon
                      key={i}
                      points={(rg.polygon || []).map((p: number[]) => p.join(',')).join(' ')}
                      fill={i === selIdx ? 'rgba(0,120,255,0.35)' : 'rgba(0,120,255,0.12)'}
                      stroke={i === selIdx ? '#005fcc' : '#0078ff'}
                      strokeWidth={Math.max(nat.w / 500, 2)}
                      style={{ pointerEvents: cropMode ? 'none' : 'auto', cursor: cropMode ? 'crosshair' : 'pointer' }}
                      onClick={(e) => { e.stopPropagation(); setSelIdx(i); }}
                    />
                  ))}
                  {cropMode && drag && (() => {
                    const r = dragRect();
                    if (!r) return null;
                    return <rect x={r[0]} y={r[1]} width={r[2] - r[0]} height={r[3] - r[1]} fill="rgba(0,200,0,0.15)" stroke="#00a000" strokeWidth={Math.max(nat.w / 500, 2)} strokeDasharray={`${Math.max(nat.w / 250, 4)}`} />;
                  })()}
                </svg>
              )}
            </div>
          </div>
          <div className="review-image-actions">
            <button type="button" className="workspace-button" onClick={() => turn(3)}>Rotate left</button>
            <button type="button" className="workspace-button" onClick={() => turn(1)}>Rotate right</button>
            <button type="button" className="workspace-button" aria-pressed={cropMode}
              onClick={() => { setCropMode(!cropMode); setDrag(null); setSelResult(null); }}>{cropMode ? 'Cancel selection' : 'Select area / add missed region'}</button>
            {prep.crop && (
              <button type="button" className="workspace-button workspace-primary" onClick={showFullPage}>Show full page (undo crop)</button>
            )}
          </div>
          {prep.crop && (
            <p className="workspace-alert is-warning" role="status">
              This page is cropped to a rectangle — the rest of the page is currently excluded. Click <b>Show full page (undo crop)</b> to bring back the whole page (keeps your saved transcript edits).
            </p>
          )}
          {visibleEntries.length === 0 && ignoredEntries.length > 0 && !cropMode && (
            <p className="workspace-alert is-warning" role="status">
              All detected regions on this page are currently ignored. You can restore them from <b>Ignored regions</b> below or add a line with <b>Select area / add missed region</b>.
            </p>
          )}
          {visibleEntries.length === 0 && ignoredEntries.length === 0 && !cropMode && !['queued', 'processing'].includes(page.status) && (
            <p className="workspace-alert is-warning" role="status">
              No text lines were found on this page. Click <b>Select area / add missed region</b>, draw a box around a handwritten line, then click <b>Add missed line</b>.
            </p>
          )}
          {cropMode && (
            <div className="review-inset">
              <p><b>Add missed handwriting (keeps the whole page):</b> {nat.w === 0 ? 'Loading the working image…' : 'Draw a box around a missed line or area, then choose an action below.'}</p>
              <div className="workspace-actions">
                <button type="button" className="workspace-button workspace-primary" onClick={() => addMissed('line')} disabled={!dragRect() || addingRegion}>
                  {addingRegion ? 'Reading & adding…' : 'Add missed line (recognizer-only)'}
                </button>
                <button type="button" className="workspace-button" onClick={() => addMissed('selection')} disabled={!dragRect() || addingRegion}>
                  Add area to regions
                </button>
              </div>
              <p className="review-word-skip">
                These add real region(s) in reading order and insert their text at the exact matching spot in your transcript — the rest of the page and its regions stay intact (saves into transcript immediately).
              </p>
              <p><b>Original tools (also available):</b></p>
              <div className="workspace-actions">
                <button type="button" className="workspace-button" onClick={applyCrop} disabled={!dragRect() || addingRegion}>Crop to area</button>
                <button type="button" className="workspace-button" onClick={() => recognize('selection')} disabled={!dragRect() || addingRegion}>Recognize area</button>
                <button type="button" className="workspace-button" onClick={() => recognize('line')} disabled={!dragRect() || addingRegion}>Recognize line</button>
              </div>
              <p className="review-word-skip">
                <b>Crop to area</b> re-OCRs only that box as the whole page (use <b>Show full page</b> to undo). <b>Recognize area/line</b> only previews text below without changing the page (you can copy or insert at caret).
              </p>
            </div>
          )}
          <details className="review-disclosure">
            <summary>Straighten and reset</summary>
            <div className="workspace-actions">
              <label className="review-range">Straighten
                <input type="range" min={-10} max={10} step={0.5} value={fine} onChange={(e) => setFine(Number(e.target.value))} />
                <span>{fine.toFixed(1)}°</span>
              </label>
              <button type="button" className="workspace-button" onClick={applyStraighten}>Apply</button>
              <button type="button" className="workspace-button workspace-quiet" onClick={reset}>Reset image</button>
            </div>
          </details>
          {visibleEntries.length > 0 && (
            <details className="review-disclosure">
              <summary>Detected regions ({visibleEntries.length})</summary>
              <div className="workspace-actions">
                <button type="button" className="workspace-button" disabled={rereadingAll}
                  onClick={rereadAllRegions}>
                  {rereadingAll ? 'Re-reading regions…' : 'Re-read ALL regions with AI'}
                </button>
              </div>
              {allProgress && <p className="review-word-skip" role="status">Working in the background — you can keep editing.</p>}
              <ul className="review-region-list">
                {visibleEntries.map(({ r: rg, i }, pos) => (
                  <li key={i}>
                    <button type="button" className="workspace-button" aria-pressed={i === selIdx} onClick={() => setSelIdx(i)}>
                      #{pos + 1} {String(rg.text).slice(0, 40) || '(empty)'}{rg.manual ? ' · added' : ''}
                    </button>
                  </li>
                ))}
              </ul>
            </details>
          )}
          {ignoredEntries.length > 0 && (
            <details className="review-disclosure">
              <summary>Ignored regions ({ignoredEntries.length})</summary>
              <p className="review-word-skip">Ignored regions are excluded from your transcript and exports. Restore any one to bring its box and text back.</p>
              <ul className="review-region-list">
                {ignoredEntries.map(({ r: rg, i }) => (
                  <li key={i} className="review-ignored-item">
                    <span className="review-ignored-label">{String(rg.text).slice(0, 60) || '(empty)'}</span>
                    <button type="button" className="workspace-button" disabled={ignoreBusy}
                      onClick={() => setRegionIgnoredAt(i, false)}>Restore</button>
                  </li>
                ))}
              </ul>
            </details>
          )}
          {sel && (
            <div className="review-inset">
              <h4>Region {selPos + 1}</h4>
              <img className="review-crop" src={api.regionCropUrl(page.id, Number(selIdx), rev + cropRev)}
                alt="Selected region crop" />
              {sel.manual && <p className="review-word-skip">Manually added region</p>}
              <div className="workspace-actions">
                <button type="button" className="workspace-button workspace-quiet"
                  disabled={selIdx !== null && rereadingIdxs.includes(Number(selIdx))}
                  onClick={() => rereadOneRegion(Number(selIdx))}>
                  {selIdx !== null && rereadingIdxs.includes(Number(selIdx))
                    ? 'Re-reading in background…'
                    : 'Re-read with AI'}
                </button>
                <button type="button" className="workspace-button is-danger" disabled={ignoreBusy}
                  title="Remove this falsely detected region and its text from your transcript (you can restore it anytime from Ignored regions)"
                  onClick={() => setRegionIgnoredAt(Number(selIdx), true)}>
                  {ignoreBusy ? 'Updating…' : 'Ignore region'}
                </button>
              </div>
              {selIdx !== null && rereadingIdxs.filter((x) => x !== Number(selIdx)).length > 0 && (
                <p className="review-word-skip">Also re-reading {rereadingIdxs.filter((x) => x !== Number(selIdx)).length} other region(s) in parallel.</p>
              )}
              <pre className="review-text">{sel.text || '(empty)'}</pre>
              <div className="workspace-actions">
                <button type="button" className="workspace-button" onClick={() => copyText(sel.text)}>Copy region</button>
                <button type="button" className="workspace-button" onClick={() => replaceRegionInTranscript(Number(selIdx), sel.text)}>Replace this region in transcript</button>
              </div>
              {(sel.htrText || sel.llmText) && (
                <div className="review-inset">
                  <h4>Re-read opinions (suggestions only)</h4>
                  {sel.htrText && (
                    <div className="workspace-actions">
                      <pre className="review-text">TrOCR: {String(sel.htrText).trim() || '(empty)'}{sel.htrScore !== undefined && ` (${Number(sel.htrScore).toFixed(2)})`}</pre>
                      <button type="button" className="workspace-button" onClick={() => copyText(sel.htrText)}>Copy</button>
                      <button type="button" className="workspace-button" onClick={() => replaceRegionInTranscript(Number(selIdx), sel.htrText)}>Replace this region in transcript</button>
                    </div>
                  )}
                  {sel.llmText && (
                    <div className="workspace-actions">
                      <pre className="review-text">LLM (context): {String(sel.llmText).trim() || '(empty)'}</pre>
                      <button type="button" className="workspace-button" onClick={() => copyText(sel.llmText)}>Copy</button>
                      <button type="button" className="workspace-button" onClick={() => replaceRegionInTranscript(Number(selIdx), sel.llmText)}>Replace this region in transcript</button>
                    </div>
                  )}
                </div>
              )}
              <RegionSpelling key={`${page.id}:${selIdx}`} text={String(sel.text || '')} lang={spellLang} enabled={spellOn}
                llmText={sel.llmText} htrText={sel.htrText}
                onCopy={copyText} onInsert={(t) => replaceRegionInTranscript(Number(selIdx), t)} />
            </div>
          )}
          {selResult && (
            <div className="review-inset">
              <h4>{selResult.kind === 'line' ? 'Line' : 'Selection'} result</h4>
              <pre className="review-text">{selResult.text || '(no text)'}</pre>
              {!selResult.pending && (
                <div className="workspace-actions">
                  <button type="button" className="workspace-button" onClick={() => copyText(selResult.text)}>Copy result</button>
                  <button type="button" className="workspace-button" onClick={() => insertAtCaret(selResult.text)}>Insert at caret</button>
                </div>
              )}
            </div>
          )}
        </div>
        <div className="review-editor">
          <div className="review-editor-heading">
            <h3><label htmlFor={transcriptId}>Editable transcript</label></h3>
            {(dirty || saved) && <span className="review-save-state" role="status">{dirty ? 'Unsaved edits' : 'Saved'}</span>}
          </div>
          <textarea id={transcriptId} className="workspace-field review-transcript" ref={areaRef}
            value={text} onChange={(e) => markDirty(e.target.value)} rows={10} readOnly={saving}
            onKeyDown={(e) => {
              if ((e.ctrlKey || e.metaKey) && e.key === 's') { e.preventDefault(); save(); }
            }} />
          <div className="workspace-actions review-editor-actions">
            <button type="button" className="workspace-button workspace-primary" onClick={save} disabled={saving}>{saving ? 'Saving…' : 'Save edit'}</button>
            <button type="button" className="workspace-button workspace-quiet" onClick={restoreRaw} disabled={saving}>Restore raw text</button>
          </div>
          <SpellingPanel text={text} textRev={textRev + spellTick} lang={spellLang} enabled={spellOn}
            onReplace={safeReplace} onSelect={selectRange}
            llmSuggestions={visibleEntries
              .map(({ r, i }) => ({ index: i, raw: String(r?.text || ''), llmText: String(r?.llmText || '').trim() }))
              .filter((x) => x.llmText && x.llmText !== x.raw.trim())}
            onReplaceRegion={replaceRegionInTranscript} />
        </div>
      </div>
    </section>
  );
}

function Detail({ id, onBack, uploadNotice, account }: { id: string; onBack: () => void; uploadNotice?: string; account: AccountActions }) {
  const [doc, setDoc] = useState<any>(null);
  const [err, setErr] = useState('');
  const [labels, setLabels] = useState(false);
  const [copied, setCopied] = useState(false);
  const [dirty, setDirty] = useState<Record<string, boolean>>({});
  const [spellLang, setSpellLang] = useState('en-US');
  const [spellOn, setSpellOn] = useState(true);
  const [spellTick, setSpellTick] = useState(0);
  const [gaveUp, setGaveUp] = useState(false);
  const pollTimer = React.useRef<ReturnType<typeof setInterval> | null>(null);
  const active = React.useRef(false);
  const anyDirty = Object.values(dirty).some(Boolean);
  useEffect(() => {
    document.title = (doc ? doc.filename : 'Handwriting AI') + (anyDirty ? ' *' : '');
    return () => { document.title = 'Handwriting AI'; };
  }, [doc?.filename, anyDirty]);
  async function refresh(poll = false, current = () => true) {
    try {
      const d = await api.fetchDocument(id);
      if (active.current && current()) setDoc(d);
      return d;
    } catch (e: any) {
      if (active.current && !poll) setErr(api.friendlyErrorMessage(e, 'We could not load this document. Please try again.'));
    }
  }
  function stopWatching() {
    if (pollTimer.current !== null) clearInterval(pollTimer.current);
    pollTimer.current = null;
  }
  function watch() {
    if (!active.current) return;
    stopWatching();
    let pending = false;
    const current = () => pollTimer.current === timer;
    const timer = setInterval(async () => {
      if (pending) return;
      pending = true;
      const d = await refresh(true, current);
      pending = false;
      if (!current()) return;
      // Keep watching while any page is queued/processing (no 5-minute give-up);
      // user can edit/save freely the whole time.
      if (d && d.status !== 'processing') { stopWatching(); return; }
    }, 3000);
    pollTimer.current = timer;
  }
  useEffect(() => {
    active.current = true;
    refresh().then((d) => { if (d?.status === 'processing') watch(); });
    api.getMe().then((m) => { setSpellLang(m.spelling_lang); setSpellOn(m.spelling_enabled); }).catch(() => {});
    return () => { active.current = false; stopWatching(); };
  }, [id]);
  async function onPrep() {
    stopWatching();
    setGaveUp(false);
    const d = await refresh();
    if (d?.status === 'processing') watch();
  }
  async function onPages() {
    await refresh();
  }
  function onDirty(pid: string, d: boolean) {
    setDirty((prev) => ({ ...prev, [pid]: d }));
  }
  useEffect(() => {
    const guard = (e: BeforeUnloadEvent) => {
      if (Object.values(dirty).some(Boolean)) e.preventDefault();
    };
    window.addEventListener('beforeunload', guard);
    return () => window.removeEventListener('beforeunload', guard);
  }, [dirty]);
  function canLeave() {
    return !anyDirty || confirm('You have unsaved edits. Leave without saving?');
  }
  const back = () => { if (canLeave()) onBack(); };
  const workspace = {
    ...account,
    onDocuments: back,
    onAccount: () => { if (canLeave()) account.onAccount?.(); },
    onLogout: async () => { if (canLeave()) await account.onLogout(); },
  };

  async function copyCombined() {
    setErr('');
    setCopied(false);
    try {
      await navigator.clipboard.writeText(combined);
      setCopied(true);
    } catch {
      setErr('Could not copy automatically — select the text and copy manually.');
    }
  }
  async function download(format: 'txt' | 'csv' | 'json' | 'pdf') {
    setErr('');
    try {
      await api.downloadExport(id, format, labels);
    } catch (e: any) {
      setErr(api.friendlyErrorMessage(e, 'We could not prepare the download. Please try again.'));
    }
  }
  const backButton = <button type="button" className="workspace-text-button review-back" onClick={back}>← All documents</button>;
  if (!doc) return (
    <Workspace {...workspace}>
      {backButton}
      {err ? <div className="workspace-alert is-error" role="alert">{err}
        <button type="button" className="workspace-button" onClick={() => {
          setErr('');
          refresh().then((d) => { if (d?.status === 'processing') watch(); });
        }}>Try again</button>
      </div> : (
        <div className="review-skeleton" role="status" aria-busy="true" aria-label="Loading document">
          <span className="sr-only">Loading document…</span>
          <span className="skeleton skeleton-line" style={{ width: '35%', height: '1.8rem' }} />
          <div className="review-skeleton-cols" aria-hidden="true">
            <span className="skeleton skeleton-block" />
            <span className="skeleton skeleton-block" />
          </div>
        </div>
      )}
    </Workspace>
  );
  const pages = doc.pages || [];
  const emptyPages = pages.filter((p: any) => !(p.edited_text || p.raw_text)).map((p: any) => p.page_no);
  const totalPages = pages.length;
  const donePages = pages.filter((p: any) => !['queued', 'processing'].includes(p.status)).length;
  const busy = doc.status === 'processing';
  const combined = pages.map((p: any) => {
    const hasIgnored = (p.regions || []).some((r: any) => r?.ignored);
    const t = p.edited_text || (hasIgnored ? '' : p.raw_text);
    return (labels ? `--- Page ${p.page_no} ---\n` : '') + t;
  }).join('\n\n');
  function jump(no: number) {
    document.getElementById('page-' + no)?.scrollIntoView({
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
      block: 'start',
    });
  }
  return (
    <Workspace {...workspace}>
      <div className="review-workspace">
        {backButton}
        <header className="workspace-heading review-heading">
          <div>
            <h1>{doc.filename}</h1>
            <div className="review-meta">
              <DocumentStatus status={doc.status} />
              <span>{totalPages} {totalPages === 1 ? 'page' : 'pages'}</span>
              {anyDirty && <span className="review-save-state" role="status">Unsaved edits</span>}
            </div>
          </div>
          <details className="workspace-menu">
            <summary className="workspace-button workspace-primary">Export</summary>
            <div className="workspace-menu-items">
              {anyDirty && <p>Exports use saved edits.</p>}
              <button type="button" onClick={() => download('pdf')}>Download PDF</button>
              <button type="button" onClick={() => download('txt')}>Download text</button>
              <button type="button" onClick={() => download('csv')}>Download CSV</button>
              <button type="button" onClick={() => download('json')}>Download JSON</button>
              <label className="workspace-checkbox">
                <input type="checkbox" checked={labels} onChange={(e) => { setLabels(e.target.checked); setCopied(false); }} />
                Include page labels
              </label>
            </div>
          </details>
        </header>
        {uploadNotice && <p className="workspace-alert is-warning" role="status">{uploadNotice}</p>}
        {err && <p className="workspace-alert is-error" role="alert">{err}</p>}
        {doc.status === 'failed' && doc.error && <p className="workspace-alert is-error" role="alert">{doc.error}</p>}
        {busy && !gaveUp && (
          <div className="workspace-alert review-progress" role="status">
            <span><span className="spin" aria-hidden="true" />Recognizing pages · {donePages} of {totalPages} complete</span>
            {totalPages > 0 && <progress aria-label="OCR progress" value={donePages} max={totalPages} />}
          </div>
        )}
        {busy && gaveUp && (
          <div className="workspace-alert is-warning" role="status">
            OCR is still running. Check again for the latest status.
            <button type="button" className="workspace-button" onClick={() => {
              setGaveUp(false);
              refresh().then((d) => { if (!d || d.status === 'processing') watch(); });
            }}>Check again</button>
          </div>
        )}
        {totalPages > 1 && (
          <nav className="review-page-nav" aria-label="Jump to page">
            <span>Pages</span>
            {pages.map((p: any) => <button type="button" className="workspace-button" key={p.id}
              aria-label={`Jump to page ${p.page_no}`} onClick={() => jump(p.page_no)}>{p.page_no}</button>)}
          </nav>
        )}
        {pages.map((p: any) => (
          <PageCard key={p.id} page={p} docId={doc.id} onPrep={onPrep} onPages={onPages} onDirty={onDirty}
            dirty={!!dirty[p.id]} spellLang={spellLang} spellOn={spellOn} spellTick={spellTick} />
        ))}
        <section className="review-combined">
          <header className="review-page-header">
            <h2>Combined transcript</h2>
            <div className="workspace-actions">
              {copied && <span className="review-save-state" role="status">Copied</span>}
              <button type="button" className="workspace-button" onClick={copyCombined}>Copy text</button>
            </div>
          </header>
          {emptyPages.length > 0 && <p className="review-empty-note">No transcript text on {emptyPages.length === 1 ? 'page' : 'pages'} {emptyPages.join(', ')}.</p>}
          <pre className="review-text">{combined || '(empty)'}</pre>
        </section>
        <div className="review-more">
          <SpellingPrefs lang={spellLang} enabled={spellOn} onChange={async () => {
            try {
              const m = await api.getMe();
              setSpellLang(m.spelling_lang);
              setSpellOn(m.spelling_enabled);
              setSpellTick((t) => t + 1);
            } catch { /* ignore */ }
          }} />
        </div>
      </div>
    </Workspace>
  );
}

export function App() {
  const [view, setView] = useState<View>({ name: 'list' });
  const [authed, setAuthed] = useState<boolean | null>(null);
  useEffect(() => {
    api.listDocuments().then(() => setAuthed(true)).catch(() => setAuthed(false));
    const onHash = () => {
      setView(parseHash() ?? { name: 'list' });
    };
    window.addEventListener('hashchange', onHash);
    const initial = parseHash();
    if (initial) setView(initial);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);
  async function quit() {
    await api.logout();
    setAuthed(false);
    setView({ name: 'auth' });
  }
  async function deleteAccount() {
    if (!confirm('Delete your account, all documents and your dictionary? This cannot be undone.')) return;
    if (!confirm('Really delete everything? Type it out: this is permanent.')) return;
    await api.deleteMe();
    setAuthed(false);
    setView({ name: 'auth' });
  }
  function goHome() {
    window.location.hash = '';
    setView({ name: 'list' });
  }
  function goAccount() {
    window.location.hash = '#/account';
    setView({ name: 'account' });
  }
  const viewKey = view.name + (view.name === 'detail' ? ':' + view.id : view.name === 'reset' || view.name === 'verify' ? ':' + view.uid : '');
  const wrapView = (node: React.ReactNode) => <div key={viewKey} className="app-view-transition">{node}</div>;
  const legal = view.name === 'privacy' ? <Privacy /> :
    view.name === 'terms' ? <Terms /> :
    view.name === 'notfound' ? <NotFound onHome={goHome} /> : null;
  if (authed === null) return (
    <div className="auth-loading" role="status" aria-busy="true">
      <span className="skeleton skeleton-line" style={{ width: '12rem', display: 'block', margin: '0 auto' }} />
    </div>
  );
  if (legal) return wrapView(
    <div style={wrap}>
      <p><button onClick={goHome}>{authed ? 'Back to documents' : 'Back to log in'}</button></p>
      {legal}
      <FooterNav />
    </div>
  );
  if (view.name === 'forgot') return wrapView(<Forgot onBack={goHome} />);
  if (view.name === 'reset') return wrapView(
    <Reset key={view.uid + view.token} uid={view.uid} token={view.token}
      onDone={() => { setAuthed(false); goHome(); }} />
  );
  if (view.name === 'verify') return wrapView(
    <Verify key={view.uid + view.token} uid={view.uid} token={view.token}
      onDone={goHome} signedIn={authed} />
  );
  if (!authed) return wrapView(<Auth onDone={() => { setAuthed(true); goHome(); }} />);
  const account = { onLogout: quit, onDeleteAccount: deleteAccount, onAccount: goAccount };
  if (view.name === 'account') {
    return wrapView(
      <Workspace {...account} onDocuments={goHome}>
        <AccountPanel onDocuments={goHome} onLogout={quit} />
      </Workspace>
    );
  }
  if (view.name === 'detail') {
    return wrapView(<Detail key={view.id} id={view.id} account={account} uploadNotice={view.uploadNotice} onBack={goHome} />);
  }
  return wrapView(
    <Workspace {...account}>
      <Documents onOpen={(id, uploadNotice) => setView({ name: 'detail', id, uploadNotice })} />
    </Workspace>
  );
}

function FooterNav() {
  return (
    <p style={{ marginTop: 32, fontSize: 12, color: '#555', textAlign: 'center' }}>
      <a href="#/privacy">Privacy</a> · <a href="#/terms">Terms</a>
    </p>
  );
}

const wrap: React.CSSProperties = { fontFamily: 'system-ui', maxWidth: 760, margin: '2rem auto', padding: '0 1rem' };
