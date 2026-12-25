FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# gunicorn 1 process + 8 threads: SQLite-safe (multi-process hits write locks;
# raise -w only after the DB moves to Postgres via DATABASE_URL).
# -t 600: LLM re-reads (and slow OCR) must outlive the 120s-class defaults.
CMD ["gunicorn", "config.wsgi:application", "-w", "1", "--threads", "8", "-b", "0.0.0.0:8000", "-t", "600"]
