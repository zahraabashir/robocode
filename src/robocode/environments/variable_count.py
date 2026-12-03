"""The contract an environment implements to be evaluated across object counts.

Generalized-planning experiments sweep the object count at evaluation, reporting a
solve-rate-vs-count curve and grouping configured ``eval_counts`` by membership
in ``design_counts`` (the unpinned-reset sampling pool). This split alone does
not establish which counts an agent tried during synthesis. The runner
needs four things from an environment to do that, and they are gathered here so the
lifecycle is not tied to one environment family.

Implementations must also accept ``options={"object_count": k}`` in ``reset`` to pin
an instance's count, and report the realized count as ``info["object_count"]`` so a
per-episode record carries it.

An implementation that builds one backend per count can also keep the agent to the
design counts while it develops: it stores its ``hold_out_from_synthesis`` setting in
``_hold_out_from_synthesis`` and calls :meth:`_check_synthesis_count` before building
or reusing a backend, the one step every way of reaching an instance goes through.
"""

from __future__ import annotations

import abc
from typing import TypeVar

from robocode.environments.base_env import BaseEnv

_StateType = TypeVar("_StateType")
_ActType = TypeVar("_ActType")


class VariableCountEnv(BaseEnv[_StateType, _ActType], abc.ABC):
    """An environment whose object count varies across resets."""

    # Class-level defaults, so a subclass that never sets them holds nothing out.
    _hold_out_from_synthesis: bool = False
    _synthesis_only: bool = False

    def restrict_to_synthesis(self) -> None:
        """Refuse every count outside ``design_counts`` from now on, if configured.

        The black-box env server calls this on each env it builds for the agent; the
        evaluation env is never restricted. Allowing only the design counts, rather
        than refusing only the evaluation counts, also closes counts the evaluation
        never uses, so the agent cannot practise on any size it would not be given.
        """
        if self._hold_out_from_synthesis:
            self._synthesis_only = True

    def _check_synthesis_count(self, count: int) -> None:
        """Raise if a restricted env is asked for a count outside the design counts.

        The message is the same for every refused count, so trying counts one by one
        does not reveal which of them the evaluation uses.
        """
        if self._synthesis_only and int(count) not in self.design_counts:
            raise ValueError(
                f"object count {count} is not available during development; the "
                f"development counts are {sorted(self.design_counts)}"
            )

    @property
    @abc.abstractmethod
    def design_counts(self) -> list[int]:
        """The object counts an unpinned reset samples from."""

    @property
    @abc.abstractmethod
    def eval_counts(self) -> list[int]:
        """The object counts swept at evaluation, including explicitly pinned counts."""

    @property
    @abc.abstractmethod
    def current_count(self) -> int:
        """The object count of the current instance."""

    @property
    def built_counts(self) -> list[int]:
        """The counts this env has built a backend for, read from its cache.

        Implementations that build one backend per count keep them in ``_backends``,
        keyed by count. The env server logs these sizes for every env it serves the
        agent, as a record of what was built that does not depend on the hold-out
        check itself.
        """
        return sorted(int(count) for count in getattr(self, "_backends", {}))

    @abc.abstractmethod
    def max_steps_for_count(self, count: int) -> int:
        """Evaluation step budget for an instance of this object count.

        Larger instances need more steps, so the horizon scales with the count;
        otherwise a big instance would be scored as failed just for hitting a fixed cap
        before it could reasonably finish.
        """
