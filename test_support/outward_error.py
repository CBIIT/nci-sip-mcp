"""Capture outward failures while callers keep their assertions outside the operation."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass


@dataclass(slots=True)
class CapturedError:
    error: BaseException | None = None


@contextmanager
def capture_outward_error(errors: list[BaseException] | None = None) -> Iterator[CapturedError]:
    captured = CapturedError()
    try:
        yield captured
    except BaseException as error:  # noqa: BLE001 - callers assert the original error/cancellation.
        captured.error = error
        if errors is not None:
            errors.append(error)
