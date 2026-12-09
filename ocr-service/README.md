# OCR service (Python)

Ported rule-for-rule from Java `engine/` + `docs/ENGINE.md §2`. Models in `../models/` (read-only).

```sh
cd ocr-service
python -m venv .venv && .venv/bin/activate
pip install -r requirements.txt
MODELS_DIR=../models python app.py            # :8001
python cli.py --images ../samples/handwriting-test.jpg   # real-pipeline smoke
python -m unittest discover -s tests -v   # pure-function tests, no models/network
```
M0 must prove: print fixture exact, handwriting tracked, PDF-rendered within delta. Until then PP-OCRv6_small stays a candidate.
