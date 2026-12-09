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

  async function saveExpected(id: string) {
    setErr('');
    try {
      await api.setExpected(id, drafts[id] ?? '');
      onChanged();
      refresh();
    } catch (e: any) {
      setErr(e.message);
    }
  }

  if (!result) return <div>{err ? <span style={{ color: 'red' }}>{err}</span> : 'Scoring…'}</div>;
  const agg = result.aggregate || {};
  return (
    <div style={{ border: '1px solid #999', padding: 12, margin: '12px 0' }}>
      <h3>Accuracy vs ground truth</h3>
      <p>
        Aggregate CER <b>{agg.cer}</b> ({agg.cer_edits}/{agg.cer_chars} chars) ·
        WER <b>{agg.wer}</b> ({agg.wer_edits}/{agg.wer_words} words) ·
        {agg.pages_scored} page(s) scored
        {result.worst_page != null && <> · worst: page {result.worst_page}</>}
      </p>
      <table style={{ borderCollapse: 'collapse', width: '100%' }}>
        <thead><tr><th>Page</th><th>CER</th><th>WER</th><th>Ground truth (type what it should say)</th><th /></tr></thead>
        <tbody>
          {(result.pages || []).map((r: any) => (
            <tr key={r.page_no} style={{ borderTop: '1px solid #ccc', background: r.page_no === result.worst_page ? '#fdecec' : undefined }}>
              <td>{r.page_no}</td>
              <td>{r.scored ? `${r.cer} (${r.cer_edits}/${r.cer_chars})` : '—'}</td>
              <td>{r.scored ? `${r.wer} (${r.wer_edits}/${r.wer_words})` : '—'}</td>
              <td>
                <textarea
                  rows={2}
                  style={{ width: '100%' }}
                  defaultValue={(pages.find((p: any) => p.page_no === r.page_no) || {}).expected_text || ''}
                  onChange={(e) => setDrafts((d) => ({ ...d, [pages.find((p: any) => p.page_no === r.page_no)?.id]: e.target.value }))}
                  placeholder="Type the correct transcript…"
                />
              </td>
              <td><button onClick={() => {
                const pg = pages.find((p: any) => p.page_no === r.page_no);
                if (pg) saveExpected(pg.id);
              }}>Save ref</button></td>
            </tr>
          ))}
        </tbody>
      </table>
      <p><button onClick={refresh}>Re-score</button> <span style={{ color: '#555' }}>Unscored pages need a ground truth above. Scoring compares raw OCR, never your edits.</span></p>
      {err && <p style={{ color: 'red' }}>{err}</p>}
    </div>
  );
}
