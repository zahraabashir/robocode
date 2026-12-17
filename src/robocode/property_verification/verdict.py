"""The outcome of checking one property on one run."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class Verdict:
    """``status`` is "pass", "fail" or "na" (not applicable to this run)."""

    status: str
    detail: str = ""


NA = Verdict("na")


def ok(detail: str = "") -> Verdict:
    """A passing verdict."""
    return Verdict("pass", detail)


def fail(detail: str) -> Verdict:
    """A failing verdict with the first violation found."""
    return Verdict("fail", detail)


def combine(verdicts: Iterable[Verdict]) -> Verdict:
    """A property's verdict for the code over all its recorded runs (catalogue,
    default run step 3): it fails if it fails on any run, and passes if it passes on
    at least one and fails on none. Runs where it is not applicable are left out; if
    no run applied, there is no evidence either way."""
    passed = False
    for verdict in verdicts:
        if verdict.status == "fail":
            return verdict
        passed = passed or verdict.status == "pass"
    return ok() if passed else Verdict("na", "not applicable on any run: no evidence")
