import logging
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from census.transcription.client import ClaudeAPIError
from census.transcription.publishing import PublicationWorker
from census.transcription.worker import ClaudeTranscriptionWorker

logger = logging.getLogger(__name__)

#: Touched on every loop iteration so the container healthcheck can tell a
#: working worker from a wedged one. The compose healthcheck must test this
#: same path.
DEFAULT_LIVENESS_FILE = "/tmp/transcription-worker-alive"


class Command(BaseCommand):
    help = (
        "Submit and collect restart-safe Claude transcription batches, and "
        "publish transcription runs in the background."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--once",
            action="store_true",
            help="Perform at most one bounded unit of work, then exit.",
        )
        parser.add_argument(
            "--idle-when-disabled",
            action="store_true",
            help="Remain alive when provider configuration is intentionally absent.",
        )
        parser.add_argument(
            "--poll-seconds",
            type=int,
            default=settings.CLAUDE_TRANSCRIPTION_POLL_SECONDS,
        )
        parser.add_argument(
            "--liveness-file",
            default=DEFAULT_LIVENESS_FILE,
            help=(
                "Path whose mtime is refreshed on every loop iteration. Pass an "
                "empty value to disable. Must match the compose healthcheck."
            ),
        )

    def handle(self, *args, **options):
        liveness = Path(options["liveness_file"]) if options["liveness_file"] else None
        self.mark_alive(liveness)

        transcriber = None
        if settings.CLAUDE_TRANSCRIPTION_ENABLED and settings.ANTHROPIC_API_KEY:
            transcriber = ClaudeTranscriptionWorker()
        elif not options["idle_when_disabled"]:
            raise CommandError(
                "Claude transcription is disabled or ANTHROPIC_API_KEY is absent."
            )
        else:
            # A deliberately disabled transcriber is still a healthy worker, and
            # run publishing does not depend on the provider at all.
            self.stdout.write(
                "Claude transcription is disabled; worker only publishes runs until "
                "restarted with provider configuration."
            )
        publisher = PublicationWorker()

        while True:
            self.mark_alive(liveness)
            try:
                changed = publisher.run_once()
            except Exception:
                logger.exception("Run publishing failed; will retry")
                close_old_connections()  # drop a broken connection; next query reconnects
                changed = False
            if transcriber is not None:
                try:
                    changed = transcriber.run_once() or changed
                except ClaudeAPIError:
                    logger.exception(
                        "Claude batch API operation failed; will retry polling"
                    )
                except Exception:
                    logger.exception("Claude transcription work failed; will retry")
                    close_old_connections()
            # Refreshed on both sides of the unit of work, so the file only goes
            # stale while run_once() is genuinely stuck rather than merely slow.
            self.mark_alive(liveness)
            if options["once"]:
                return
            if not changed:
                time.sleep(max(options["poll_seconds"], 1))

    @staticmethod
    def mark_alive(path):
        """Refresh the liveness file, never failing the worker over it."""
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        except OSError:
            # Losing the file is itself a reason for the healthcheck to fail,
            # so log and carry on rather than killing an otherwise-fine worker.
            logger.warning("Could not refresh liveness file %s", path, exc_info=True)
