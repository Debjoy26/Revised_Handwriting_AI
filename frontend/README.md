# Frontend — React + TypeScript (Vite)

Browser UI for the **live Handwriting AI web app**. Talks **only** to Django `backend/` over `/api/...` — never directly to `ocr-service` or Ollama.

## Local development

```sh
cd frontend
npm ci
npm run dev      # Vite on :5173; vite.config.ts proxies /api -> http://127.0.0.1:8000
npm run build    # runs `tsc --noEmit && vite build` -> dist/
```
Run local Django `backend` on `127.0.0.1:8000` (or Docker local stack) for `npm run dev` to proxy to.

## Production (single-origin on Hostinger VPS)

- Production domain is **`https://handwriting.maxdigitaltechnologies.com`** — **host nginx** serves `dist/` from `/var/www/handwriting/dist` and proxies `/api/` to Docker `lb` (`127.0.0.1:8055`). **Not Caddy, not split cloud hosting.**
- Leave **`VITE_API_BASE` unset/empty** in production builds so `api.ts` uses same-origin relative `/api/...` paths (`const API_BASE = import.meta.env.VITE_API_BASE || ''`).
- Upload from Windows PowerShell (`assets/` first, then `dist/*`):
  ```powershell
  npm run build
  scp -r dist/assets/* root@189.31.45.199:/var/www/handwriting/dist/assets/
  scp -r dist/* root@189.31.45.199:/var/www/handwriting/dist/
  ```
- Full deploy steps and backend deploys: [`../docs/DEPLOY.md`](../docs/DEPLOY.md), [`../docs/PRODUCTION_HANDOVER.md`](../docs/PRODUCTION_HANDOVER.md).

## Structure & conventions (keep these intact)

| File | Role |
|---|---|
| `api.ts` | All HTTP calls, CSRF header, `Idempotency-Key` on POST (auto-retries once on instant connection failure only), timeouts, `friendlyErrorMessage` / `friendlyMessage` user-safe messages. `requestId` (`X-Request-ID`) kept on `ApiError.requestId` for debugging. |
| `App.tsx` | Top-level view state (hash routes), document review workspace, `PageCard` region overlay, transcript editor, region re-read / ignore / restore, spelling prefs. |
| `Documents.tsx` | Document library: upload (`<label>` native file input — no programmatic `.click()`), drag/drop, 300ms debounced search, pagination (25/page), skeleton rows. |
| `Workspace.tsx` | App sidebar shell + Account dropdown + **`AccountPanel`** (`#/account` Account details card: username, email, role, member since, copy username). |
| `Auth.tsx` | Login, signup, forgot/reset password, email verification (`#/reset`, `#/verify`, `#/forgot`). Uses `StrengthMeter` password rules. |
| `Spelling.tsx` | Spelling suggestions (debounced, spellcheck words, personal dictionary prefs). |
| `Legal.tsx` | Privacy / Terms / 404 pages (`#/privacy`, `#/terms`). |
| `regionSpans.ts` | Exact region-to-transcript span mapping (`computeRegionSpans`, `shiftSpans`, `applyServerDelta`) — never search from position 0 so repeated words never replace wrong occurrence. |
| `workspace.css`, `auth.css` | Notebook-style theme, skeleton loaders, view transitions (`prefers-reduced-motion` respected), responsive breakpoints (850px mobile sidebar switches to top bar). |

### Hard rules for anyone editing this frontend
1. **No raw errors shown to users:** never render `e.message` or `.message` from server/worker responses, and **never use `console.*`**. Always display errors via `api.friendlyErrorMessage(error, 'Friendly fallback sentence.')` (messages never contain HTTP status codes, stack/RuntimeError strings, URLs, or `[ref:]` tags).
2. **409 conflict checks use `e?.status === 409` / `e?.status !== 409`** (`ApiError.status`), never `e.message.includes('409')`.
3. **Region indices stay server indices:** `page.regions` is the authoritative array (`idx` on `/regions/<idx>/reread|crop|ignore/` refers to its index). Ignored regions (`r.ignored`) are hidden from overlay/main list for display via `visibleEntries` carrying original `i`, and listed separately under **Ignored regions** with Restore — do not reindex into server calls.
4. **Raw OCR immutable:** frontend edits `edited_text` via `api.updatePage`; never overwrite `raw_text` or `regions` directly.
5. **Keep accessibility & reduced-motion support** (`aria-*`, `sr-only`, `prefers-reduced-motion`) and responsive behavior on phone/tablet widths (sidebar nav hidden below 850px — provide visible back buttons on pages like Account).
6. **Hash routing:** navigation uses `window.location.hash` (`#/account`, etc.) handled by `parseHash()` in `App.tsx` — add new routes to both `View` union and `parseHash` (and avoid paths outside hash routes that collide with `/admin` or `/api` on host nginx).
