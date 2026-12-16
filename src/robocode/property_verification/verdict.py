"""The outcome of checking one property on one run."""

from __future__ import annotations

from dataclasses import dataclass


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
