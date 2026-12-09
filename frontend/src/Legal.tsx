import React from 'react';

/* Short-form notices for the private beta. These are NOT legal advice and
 * have NOT been reviewed by counsel — get a review before public launch. */

export function Privacy() {
  return (
    <div>
      <h1>Privacy Policy</h1>
      <p><em>Last updated: December 2026. Private beta version — no legal review yet.</em></p>
      <h2>What we store</h2>
      <ul>
        <li><b>Your account:</b> username, email address, and a hashed password (we never see the password itself).</li>
        <li><b>Your documents:</b> the images or PDFs you upload, the raw OCR output, your edited transcripts, and per-page preparation settings.</li>
        <li><b>Your dictionary:</b> words you add to your personal spelling dictionary.</li>
      </ul>
      <h2>What we do with it</h2>
      <p>We use your data only to run the service: recognition, review, and export. We do not sell data, show ads, or share uploads with third parties. OCR runs on our own server; uploads are never used to train models without your separate, explicit consent.</p>
      <h2>Cookies</h2>
      <p>We set two strictly-necessary cookies and nothing else: a session cookie that keeps you logged in, and a CSRF cookie that protects forms. No analytics or tracking cookies.</p>
      <h2>Your control</h2>
      <p>You can delete any document (with all its pages) at any time, remove words from your dictionary, and ask for full account deletion — which removes your account, documents, and dictionary — from the account area.</p>
      <h2>Security</h2>
      <p>Traffic is encrypted in transit (HTTPS). If you believe your account is compromised, reset your password immediately and tell us.</p>
    </div>
  );
}

export function Terms() {
  return (
    <div>
      <h1>Terms of Service</h1>
      <p><em>Last updated: December 2026. Private beta version — no legal review yet.</em></p>
      <h2>The service</h2>
      <p>Handwriting AI extracts text from images you upload and helps you review it. Recognition is automated and imperfect: <b>always review important text yourself</b>. We make no guarantee the output is correct or complete.</p>
      <h2>Your content</h2>
      <p>You keep all rights to your uploads and transcripts. By uploading, you confirm you have the right to process those images, and you grant us only the technical permission to store and process them for the service.</p>
      <h2>Acceptable use</h2>
      <p>Do not upload content you have no right to process, do not abuse the service or others' accounts, and do not attempt to break rate limits, access controls, or other users' data.</p>
      <h2>Availability</h2>
      <p>This is beta software provided as-is, without warranties. We may change, suspend, or discontinue parts of the service, and we back up data on a best-effort schedule — keep your own copies of anything irreplaceable (export regularly).</p>
      <h2>Accounts</h2>
      <p>You are responsible for keeping your password safe and for activity under your account. We may suspend accounts that abuse the service.</p>
    </div>
  );
}

export function NotFound({ onHome }: { onHome: () => void }) {
  return (
    <div style={{ textAlign: 'center', padding: '48px 0' }}>
      <div style={{ fontSize: 48 }}>🐼🔍</div>
      <h1>Page not found</h1>
      <p>That link doesn’t point anywhere here. Your documents are safe — head back.</p>
      <button onClick={onHome}>Back to documents</button>
    </div>
  );
}
