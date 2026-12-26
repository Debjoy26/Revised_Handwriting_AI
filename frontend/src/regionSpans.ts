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
