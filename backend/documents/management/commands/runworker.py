import logging

from django.core.management.base import BaseCommand

from documents.worker import run_jobs_once, run_worker_loop


class Command(BaseCommand):
    help = "Run a bounded, fair background job worker pool on selected lanes."

    def add_arguments(self, parser):
        parser.add_argument("--lanes", default="ocr,rec,llm", help="Comma-separated lanes (ocr,rec,llm)")
        parser.add_argument("--concurrency", type=int, default=2, help="Max concurrent jobs in this process")
        parser.add_argument("--once", action="store_true", help="Drain available jobs synchronously and exit")

    def handle(self, *args, **opts):
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
        lanes = tuple(l.strip() for l in str(opts["lanes"]).split(",") if l.strip())
        if not lanes:
            self.stderr.write("no lanes given")
            return
        if opts["once"]:
            n = run_jobs_once(lanes)
            self.stdout.write(self.style.SUCCESS(f"processed {n} job(s)"))
            return
        run_worker_loop(lanes, max(1, opts["concurrency"]))
