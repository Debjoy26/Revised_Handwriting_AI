FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Phase 1: web tier runs NO inline OCR/LLM — slow jobs are 202 + job_id. Postgres
# via DATABASE_URL supports multiple gunicorn workers; timeouts stay short.
CMD ["gunicorn", "config.wsgi:application", "-w", "2", "--threads", "4", "-b", "0.0.0.0:8000", "-t", "120"]
