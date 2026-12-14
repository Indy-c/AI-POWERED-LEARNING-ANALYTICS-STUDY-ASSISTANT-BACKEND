import logging
from contextlib import contextmanager
from time import perf_counter
from typing import Iterator, Literal, get_args

from app.core.database import SessionLocal
from app.domains.admin.model import AICall

logger = logging.getLogger(__name__)
AIOperation = Literal["summary", "flashcards", "quiz", "roadmap", "study_outline", "study_lesson", "study_quiz", "tutor"]
_OPERATIONS = frozenset(get_args(AIOperation))


def record_ai_call(operation: AIOperation, *, succeeded: bool, elapsed_ms: int) -> None:
    """Best-effort sink; only controlled labels, outcome, and timing are allowed."""
    if (
        not isinstance(operation, str) or operation not in _OPERATIONS
        or type(succeeded) is not bool or type(elapsed_ms) is not int or not 0 <= elapsed_ms <= 2_147_483_647
    ):
        logger.warning("Invalid AI telemetry metadata; event skipped")
        return

    try:
        with SessionLocal() as db:
            db.add(AICall(operation=operation, succeeded=succeeded, elapsed_ms=elapsed_ms))
            db.commit()
    except Exception:
        # A telemetry failure must not mask an AI result or expose connection details.
        logger.warning("Could not store AI telemetry")


@contextmanager
def track_ai_call(operation: AIOperation) -> Iterator[None]:
    """Measure one attempted provider call without inspecting its inputs or result."""
    started = perf_counter()
    succeeded = False
    try:
        yield
        succeeded = True
    finally:
        record_ai_call(operation, succeeded=succeeded, elapsed_ms=round((perf_counter() - started) * 1000))
