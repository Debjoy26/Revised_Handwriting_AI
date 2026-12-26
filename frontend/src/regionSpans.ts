/**
 * Deterministic mapping from OCR regions to their exact [start, end) slices in
 * the transcript (UTF-16 offsets, matching JS string indices).
 *
 * Raw OCR builds combinedText from regions in array order: boxes on a line are
 * joined by ' ', lines by '\n'. So region i can ONLY sit after region i-1,
 * separated by whitespace. We never search from position 0 and never wrap
 * around, so repeated words ("the", "Can") never replace the wrong occurrence.
 */

export type Span = [number, number];

const WS = /[\s\u00A0]/;
const BOUNDARY = /[\s\p{P}\p{S}]/u;

function isBoundary(text: string, idx: number): boolean {
  return idx <= 0 || idx >= text.length || BOUNDARY.test(text[idx]);
}

function skipWs(text: string, pos: number): number {
  let p = pos;
  while (p < text.length && WS.test(text[p])) p++;
  return p;
}

export function computeRegionSpans(rawText: string, regionTexts: string[]): Span[] {
  const spans: Span[] = [];
  let cursor = 0;
  for (const raw0 of regionTexts) {
    const raw = String(raw0 ?? '');
    if (!raw) {
      spans.push([cursor, cursor]);
      continue;
    }
    let s = -1;
    const wsPos = skipWs(rawText, cursor);
    if (rawText.startsWith(raw, cursor)) {
      s = cursor;
    } else if (rawText.startsWith(raw, wsPos)) {
      s = wsPos;
    } else {
      // Fallback: whole-phrase occurrence at/after cursor, never inside another word.
      let at = rawText.indexOf(raw, cursor);
      while (at >= 0) {
        if (isBoundary(rawText, at) && isBoundary(rawText, at + raw.length)) break;
        at = rawText.indexOf(raw, at + 1);
      }
      s = at;
    }
    if (s < 0) {
      // Region edited away: leave cursor where the previous region ended so
      // later regions keep their exact positions instead of drifting.
      spans.push([-1, -1]);
    } else {
      spans.push([s, s + raw.length]);
      cursor = s + raw.length;
    }
  }
  return spans;
}

/** Shift tracked spans across a text change (user typing or region replace),
 * computed from the single common-prefix/suffix diff between oldText and newText. */
export function shiftSpans(spans: Span[], oldText: string, newText: string): Span[] {
  if (oldText === newText) return spans.map(([s, e]) => [s, e]);
  const minLen = Math.min(oldText.length, newText.length);
  let p = 0;
  while (p < minLen && oldText[p] === newText[p]) p++;
  let suf = 0;
  while (suf < minLen - p && oldText[oldText.length - 1 - suf] === newText[newText.length - 1 - suf]) suf++;
  const oldEnd = oldText.length - suf;
  const newEnd = newText.length - suf;
  const delta = newEnd - oldEnd;
  return spans.map(([s, e]) => {
    if (s < 0) return [-1, -1];
    if (e <= p) return [s, e];
    if (s >= oldEnd) return [s + delta, e + delta];
    const ns = s < p ? s : p;
    const ne = e > oldEnd ? e + delta : newEnd;
    return [ns, Math.max(ns, ne)];
  });
}

export function replaceInSpan(text: string, span: Span, rep: string): { next: string; span: Span } | null {
  const [s, e] = span;
  if (s < 0 || e < s || e > text.length) return null;
  return { next: text.slice(0, s) + rep + text.slice(e), span: [s, s + rep.length] };
}

/** Single common-prefix/suffix edit [start, oldEnd) replaced by newText slice to newEnd. */
export function diffEdit(oldText: string, newText: string): [number, number, number] {
  const minLen = Math.min(oldText.length, newText.length);
  let p = 0;
  while (p < minLen && oldText[p] === newText[p]) p++;
  let suf = 0;
  while (suf < minLen - p && oldText[oldText.length - 1 - suf] === newText[newText.length - 1 - suf]) suf++;
  return [p, oldText.length - suf, newText.length - suf];
}

function mapThrough(pos: number, us: number, uOldEnd: number, uNewEnd: number): number {
  if (pos <= us) return pos;
  if (pos >= uOldEnd) return pos + (uNewEnd - uOldEnd);
  // Inside user's concurrently edited range: clamp to end of user's edit so
  // we never cut away what the user just typed.
  return uNewEnd;
}

/** Merge a background job's server-side transcript change (beforeText -> serverText)
 * into the user's CURRENT local text (which may have had concurrent keystrokes).
 * Never silently discards local typing. */
export function applyServerDelta(beforeText: string, serverText: string, currentText: string): string {
  if (currentText === beforeText) return serverText;
  if (serverText === beforeText) return currentText;
  const [ss, sOldEnd, sNewEnd] = diffEdit(beforeText, serverText);
  const [us, uOldEnd, uNewEnd] = diffEdit(beforeText, currentText);
  const rep = serverText.slice(ss, sNewEnd);
  // Overlapping edits (user typed right inside the exact slice server replaced):
  // keep user's typed characters as well — never silently drop them.
  if (ss < uOldEnd && sOldEnd > us) {
    const userIns = currentText.slice(us, uNewEnd);
    const cs = mapThrough(ss, us, uOldEnd, uNewEnd);
    const ce = mapThrough(sOldEnd, us, uOldEnd, uNewEnd);
    return currentText.slice(0, cs) + rep + userIns + currentText.slice(Math.max(cs, ce));
  }
  const cs = mapThrough(ss, us, uOldEnd, uNewEnd);
  const ce = mapThrough(sOldEnd, us, uOldEnd, uNewEnd);
  return currentText.slice(0, cs) + rep + currentText.slice(ce);
}
