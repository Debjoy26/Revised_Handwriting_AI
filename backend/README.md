# Backend (Django+DRF)

New non-monolithic API. Existing Java desktop is untouched.

```sh
cd backend
python -m venv .venv && .venv/bin/activate  # windows: .venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py createsuperuser   # superuser sees everything in /admin/
python manage.py runserver         # :8000, frontend proxies /api here
python manage.py test              # unit + api tests (inline worker, mocked OCR HTTP)
```

Env: `OCR_SERVICE_URL=http://127.0.0.1:8001` (Day-1: Java sidecar, later: `ocr-service/`).
Caps: image 15 MiB (`NBAI_MAX_IMAGE_BYTES`), PDF 32 MiB / 50 pages (see `config/settings.py`).
Quotas: auth 10/min, uploads 60/hour, **OCR 30/min per user** (`NBAI_OCR_QUOTA`) shared across uploads + recognize; 429 with `Retry-After`. Polling/export exempt. Selected-region spelling suggestions default to **60/min per user** (`NBAI_SPELLING_QUOTA`).

Spelling uses the bundled, checksum-verified SCOWL-derived Hunspell 2026.02.25 dictionaries for US, UK and Canadian English. `POST /api/spelling/region/` returns suggestions for every flagged word in a selected OCR region; raw OCR remains unchanged. Dictionary provenance and licenses are in `spelling/dictionaries/` and `licenses/`.
