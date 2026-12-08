"""A short fingerprint of an environment state, to tell scenes apart.

Two states get the same fingerprint exactly when they hold the same numbers. An
object-centric state is read object by object (name and feature values), so states
with different object counts can be compared; anything else is read as an array.
Numbers are compared at float32 precision: the env holds float64 states, but the
agent's client holds float32 copies, so a state it sends back must still match the
one the env produced. Different scenes differ far beyond that rounding.
The one-development-scene mode uses it to recognize states the environment itself
produced, and the env server uses it to log how many different scenes the agent
looked at.
"""

from __future__ import annotations

import hashlib
from typing import Any

import numpy as np


def scene_fingerprint(state: Any) -> str:
    """A 16-character hex digest of the state's numbers."""
    data = getattr(state, "data", None)
    if isinstance(data, dict):
        items = sorted((obj.name, _numbers(values)) for obj, values in data.items())
        payload = repr(items).encode()
    else:
        payload = _numbers(state)
    return hashlib.sha256(payload).hexdigest()[:16]


def _numbers(values: Any) -> bytes:
    return np.asarray(values, dtype=np.float32).tobytes()
