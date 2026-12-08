# Shared contracts

* HTTP shape: see `../ocr-api/openapi.yaml` (frozen reference for `POST /v1/ocr` codes: `recognized/no_text/busy/413`).
* Internal jobs: `job_schema.json` (`document_id + page_no + image_sha256`, idempotent).
* Eval: `../eval/cases.tsv` + `../src/test/resources/fixtures/print-900x500.expected.txt` stay the regression gate.
