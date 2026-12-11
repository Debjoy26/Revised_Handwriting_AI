import React, { useEffect, useState } from 'react';
import * as api from './api';

/**
 * Accuracy panel: type the ground truth per page, get CER/WER per page,
 * aggregate and worst page. Raw OCR is what's scored — never the edits.
 */
export function EvalPanel({ docId, pages, onChanged }: { docId: string; pages: any[]; onChanged: () => void }) {
  const [result, setResult] = useState<any>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [err, setErr] = useState('');

  async function refresh() {
    setErr('');
    try {
      setResult(await api.getEval(docId));
    } catch (e: any) {
      setErr(e.message);
    }
  }
  useEffect(() => { refresh(); }, [docId]);

  async function saveExpected(id: string, text: string) {
    setErr('');
    try {
      await api.setExpected(id, text);
      onChanged();
      refresh();
    } catch (e: any) {
      setErr(e.message);
    }
  }

  if (!result) return err ? <p className="workspace-alert is-error" role="alert">{err}</p> : <p role="status">Scoring…</p>;
  const agg = result.aggregate || {};
  return (
    <div className="review-accuracy">
      <h3>Accuracy against reference text</h3>
      <p>
        CER <b>{agg.cer}</b> ({agg.cer_edits}/{agg.cer_chars} characters) ·
        WER <b>{agg.wer}</b> ({agg.wer_edits}/{agg.wer_words} words) ·
        {agg.pages_scored} {agg.pages_scored === 1 ? 'page' : 'pages'} scored
      </p>
      <p>Enter a reference transcript to score the raw OCR output.</p>
      <ul className="review-ref-list">
        {(result.pages || []).map((r: any) => {
          const page = pages.find((p: any) => p.page_no === r.page_no);
          if (!page) return null;
          const reference = drafts[page.id] ?? page.expected_text ?? '';
          return (
            <li className="review-inset" key={page.id}>
              <h4><label htmlFor={`reference-${page.id}`}>Page {r.page_no} reference</label></h4>
              <p>{r.scored
                ? `CER ${r.cer} (${r.cer_edits}/${r.cer_chars}) · WER ${r.wer} (${r.wer_edits}/${r.wer_words})`
                : 'Unscored'}{r.page_no === result.worst_page && ' · Highest error rate'}</p>
              <textarea id={`reference-${page.id}`} className="workspace-field" rows={2} value={reference}
                onChange={(e) => setDrafts((d) => ({ ...d, [page.id]: e.target.value }))} />
              <button type="button" onClick={() => saveExpected(page.id, reference)}>Save reference</button>
            </li>
          );
        })}
      </ul>
      <button type="button" onClick={refresh}>Re-score</button>
      {err && <p className="workspace-alert is-error" role="alert">{err}</p>}
    </div>
  );
}
