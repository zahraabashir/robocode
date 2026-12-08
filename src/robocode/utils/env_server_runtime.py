"""Black-box environment server runtime (the subprocess entry point).

Launched by :func:`robocode.utils.env_server.env_server_running` as
``python -m robocode.utils.env_server_runtime``. This module holds the
serving loop, the render_state handler, and the env-dependent
check_action_collision primitive, all of which depend on the environment
source (and render needs matplotlib/imageio). It is kept separate from
``env_server`` (the import-facing API the approaches import) because these
render/primitive imports reach back into the approaches, so folding them into
``env_server`` would create an import cycle.

The policy render (``render_policy``) runs entirely in the sandbox, not
here: the client drives the env step by step and asks this server only to
render the states it visits via ``render_state``. That way no agent code
runs host-side, so a black-box agent cannot reach the env source through
rendering.

See :mod:`robocode.utils.env_server` for the wire protocol.
"""

from __future__ import annotations

import argparse
import gc
import json
import logging
import os
import secrets
import signal
import socketserver
import sys
import threading
import time
import traceback
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import imageio.v3 as iio
import numpy as np
from hydra.utils import instantiate
from omegaconf import OmegaConf
from relational_structs import Object, ObjectCentricState, Type

from robocode.environments.variable_count import VariableCountEnv
from robocode.primitives import crv_motion_planning, crv_motion_planning_grasp
from robocode.primitives.check_action_collision import check_action_collision
from robocode.primitives.crv_motion_planning import CRVActionLimits, CRVConfig
from robocode.primitives.crv_motion_planning_grasp import (
    CRVGraspWaypoint,
    RelativeGraspPose,
)
from robocode.rendering.render_state import render_state as render_state_fn
from robocode.utils.env_server import (
    decode,
    decode_registered_codec,
    encode,
    serialize_space,
)
from robocode.utils.render_paths import safe_label, unique_path
from robocode.utils.telemetry import fingerprint, log_event

logger = logging.getLogger(__name__)

# Short module names the agent may target with a remote-module proxy. Only these
# modules are reachable through the getattr/call commands; any other name is
# rejected (see _resolve_getattr_target). Mirrors
# robocode.primitives.REMOTE_MODULE_PRIMITIVES.
_REMOTE_MODULES: dict[str, Any] = {
    "crv_motion_planning": crv_motion_planning,
    "crv_motion_planning_grasp": crv_motion_planning_grasp,
}

# SECURITY ALLOWLISTS. The getattr/call commands run on the host, which has the
# full filesystem and the env source, so the reachable surface must be an
# explicit allowlist, NOT a denylist. A denylist (e.g. "block dunders") is
# insufficient: the planner modules do ``import numpy as np`` and import
# kinder.envs types at module scope, so a non-underscore attribute like
# ``crv_motion_planning.np`` would otherwise hand the agent the live numpy
# module (np.load with pickle is host RCE; np.fromfile/save are host file I/O)
# or the very kinder.envs classes blackbox withholds. So we expose only the
# named public planner API per module, and only named methods/attrs per domain
# type. Anything else is refused.
_REMOTE_MODULE_API: dict[str, frozenset[str]] = {
    "crv_motion_planning": frozenset(
        {
            "plan_crv_actions",
            "plan_crv_base_actions",
            "plan_crv_holding_actions",
            "crv_action_plan_to_pose_plan",
            "crv_pose_plan_to_action_plan",
            "CRVConfig",
            "CRVActionLimits",
        }
    ),
    "crv_motion_planning_grasp": frozenset(
        {
            "plan_crv_grasp",
            "RelativeGraspPose",
        }
    ),
}

# Per-type method/attribute allowlist for handles, checked by isinstance. These
# are the only domain objects a handle ever wraps (devectorize results, planner
# inputs/outputs); each exposes only safe, public, value-returning members.
_HANDLE_API: tuple[tuple[type, frozenset[str]], ...] = (
    (
        ObjectCentricState,
        frozenset(
            {
                "get",
                "set",
                "copy",
                "get_object_from_name",
                "get_objects",
                "get_object_names",
                "vec",
            }
        ),
    ),
    (Object, frozenset({"name", "type", "is_instance"})),
    (Type, frozenset({"name"})),
    (CRVConfig, frozenset({"x", "y", "theta"})),
    (CRVActionLimits, frozenset({"max_dx", "max_dy", "max_dtheta"})),
    (RelativeGraspPose, frozenset({"x", "y", "theta"})),
    (CRVGraspWaypoint, frozenset({"x", "y", "theta", "arm_joint", "vacuum"})),
)

_HANDLE_TAG = "__handle__"
_NDARRAY_TAG = "__ndarray__"
_MODULE_TAG = "__module__"
_SET_TAG = "__set__"

# render_state_fn (kinder render_2dstate) drives the global pyplot state machine
# (plt.subplots / plt.tight_layout / plt.close), which is not thread-safe. Each
# connection runs in its own ThreadingTCPServer thread, so serialize the
# matplotlib render across connections. Env stepping stays concurrent.
_RENDER_LOCK = threading.Lock()

# Each connection builds its own env, and a MuJoCo env owns a render context
# (kinder's MjRenderContext). That context is released only by ``__del__``: the env's
# own ``close()`` never reaches it. Left alone it is therefore freed whenever the GC
# next runs, on whatever thread happens to trigger a collection -- and freeing a CGL
# context from a thread that does not own it segfaults on macOS, taking the whole
# server down mid-run:
#
#     glDeleteTextures <- mjr_freeContext <- slot_tp_finalize <- gc_collect_main
#
# So a connection tears its env down on the thread that built it and forces the
# collection that runs the finalizer, rather than leaving the timing to chance.
# Because every connection does this, no env survives its connection, so none is left
# for a later collection to finalize on an unrelated thread. This lock additionally
# keeps two threads from building or freeing GL contexts at the same time.
_ENV_LIFECYCLE_LOCK = threading.Lock()

# Minimum seconds between rewrites of the usage file while requests stream in.
_USAGE_WRITE_INTERVAL_S = 1.0


class _UsageCounts:
    """The agent's requests to this server, counted by command for the results.

    Counted at the dispatch boundary by request command, like the telemetry in
    ``_log_agent_op``, so the server's own reset at connect time and the
    save/restore inside render_state never count. ``ok`` holds requests that
    succeeded and ``failed`` those that raised.

    The totals go to *path* as JSON. The file is rewritten whenever a connection
    opens or closes, at most every ``_USAGE_WRITE_INTERVAL_S`` while requests
    arrive, and when the server receives SIGTERM at the end of the run (see
    ``main``), so the final file holds every request. A request is counted
    before its reply is sent.

    For a variable-count env the file also holds ``sizes``: ``built``, every object
    count any served env built a backend for (read from the env's own cache, so it
    does not rely on the hold-out check); ``served``, the count of each successful
    agent reset; and ``refused``, the size each failed reset or render_state asked
    for (``"state"`` when it sent a state instead of a count). With
    ``hold_out_from_synthesis`` on, ``built`` and ``served`` must hold design
    counts only. ``scenes`` lists the fingerprint of every scene the agent's
    requests built by seed (resets, renders and render_policy rollouts; not the
    server's own reset at connect time), so its length is the number of different
    scenes the agent looked at. With ``development_scene_seed`` set it must hold
    one fingerprint, and ``development_scene`` records that scene's seed and count.
    """

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._ok: Counter[str] = Counter()
        self._failed: Counter[str] = Counter()
        self._connections = 0
        self._last_write = float("-inf")
        self._sizes_seen = False
        self._built: set[int] = set()
        self._served: Counter[int] = Counter()
        self._refused: Counter[str] = Counter()
        self._scenes: set[str] = set()
        self._development_scene: tuple[int, int] | None = None

    def add_connection(self) -> None:
        """Count a new client connection and write the totals."""
        with self._lock:
            self._connections += 1
            self._write()

    def add_request(self, cmd: str, ok: bool) -> None:
        """Count one dispatched request."""
        with self._lock:
            (self._ok if ok else self._failed)[cmd] += 1
            if time.monotonic() - self._last_write >= _USAGE_WRITE_INTERVAL_S:
                self._write()

    def add_sizes(self, env: Any, request: dict[str, Any] | None, ok: bool) -> None:
        """Record the sizes behind one request (or the connection's first reset)."""
        if not isinstance(env, VariableCountEnv):
            return
        with self._lock:
            self._sizes_seen = True
            self._built.update(env.built_counts)
            take = getattr(env, "take_scene_fingerprints", None)
            scenes = take() if take is not None else []
            self._development_scene = getattr(env, "development_scene", None)
            if request is None:
                # The server's own reset at connect time: not shown to the agent.
                return
            self._scenes.update(scenes)
            if ok and request.get("cmd") == "reset":
                self._served[int(env.current_count)] += 1
            asked = _asked_size(request)
            if not ok and asked is not None:
                self._refused[asked] += 1

    def flush(self) -> None:
        """Write the current totals."""
        with self._lock:
            self._write()

    def _write(self) -> None:
        self._last_write = time.monotonic()
        if self._path is None:
            return
        data = {
            "connections": self._connections,
            "ok": dict(self._ok),
            "failed": dict(self._failed),
        }
        if self._sizes_seen:
            data["sizes"] = {
                "built": sorted(self._built),
                "served": {str(k): n for k, n in sorted(self._served.items())},
                "refused": dict(self._refused),
                "scenes": sorted(self._scenes),
            }
            if self._development_scene is not None:
                seed, count = self._development_scene
                data["development_scene"] = {"seed": seed, "object_count": count}
        tmp = self._path.with_name(self._path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError:
            logger.warning("Could not write %s", self._path, exc_info=True)


def _asked_size(request: dict[str, Any]) -> str | None:
    """The size a reset or render_state request asked for, as a log key."""
    cmd = request.get("cmd")
    if cmd == "reset":
        options = request.get("options")
        if isinstance(options, dict):
            if "object_count" in options:
                return str(options["object_count"])
            if "init_state" in options:
                return "state"
    elif cmd == "render_state":
        if request.get("state") is not None:
            return "state"
        if request.get("object_count") is not None:
            return str(request["object_count"])
    return None


class _HandleRegistry:
    """Per-connection table of host objects the agent holds by reference.

    The agent never receives host objects themselves; for anything that is not a
    JSON scalar/ndarray/container, ``encode_ref`` stores the object here and
    sends back an opaque ``{"__handle__": id}`` token. A later request that names
    the handle resolves it through ``get``. The registry lives only for the
    connection and is dropped when it closes, so handles cannot leak across
    connections or outlive the env.
    """

    def __init__(self) -> None:
        self._objects: dict[str, Any] = {}
        self._counter = 0

    def register(self, obj: Any) -> str:
        """Store *obj* and return a fresh handle id."""
        handle_id = f"h{self._counter}"
        self._counter += 1
        self._objects[handle_id] = obj
        return handle_id

    def get(self, handle_id: str) -> Any:
        """Look up a handle, raising loudly if it is unknown."""
        if handle_id not in self._objects:
            raise ValueError(f"Unknown handle id: {handle_id!r}")
        return self._objects[handle_id]

    def clear(self) -> None:
        """Drop all handles (called when the connection closes)."""
        self._objects.clear()


def encode_ref(obj: Any, registry: _HandleRegistry) -> Any:
    """Encode *obj* for the wire, registering non-JSON objects as handles.

    Scalars, strings, booleans, and None go inline; numpy scalars become their
    Python value; numpy arrays use the existing ``{"__ndarray__": ...}`` tag;
    lists/tuples and str-keyed dicts recurse. Anything else (an
    ObjectCentricState, Object, Type, CRVConfig, planner result, ...) is stored
    in *registry* and represented by an opaque handle. The ``type`` field is
    informational only, so the agent can see what kind of object it holds.
    """
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, np.ndarray):
        return {_NDARRAY_TAG: obj.tolist(), "dtype": str(obj.dtype)}
    if isinstance(obj, dict) and all(isinstance(key, str) for key in obj):
        return {key: encode_ref(value, registry) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [encode_ref(value, registry) for value in obj]
    if isinstance(obj, (set, frozenset)):
        # Preserve set semantics across the wire (e.g. get_object_names()
        # returns a set); the client rebuilds a set so the agent sees the same
        # type it gets at eval.
        return {_SET_TAG: [encode_ref(value, registry) for value in obj]}
    return {_HANDLE_TAG: registry.register(obj), "type": type(obj).__name__}


def decode_ref(obj: Any, registry: _HandleRegistry) -> Any:
    """Decode a wire value, resolving handles back to their host objects."""
    if isinstance(obj, dict):
        if _HANDLE_TAG in obj:
            return registry.get(obj[_HANDLE_TAG])
        if _NDARRAY_TAG in obj:
            return np.array(obj[_NDARRAY_TAG], dtype=np.dtype(obj["dtype"]))
        if _SET_TAG in obj:
            return {decode_ref(value, registry) for value in obj[_SET_TAG]}
        # A by-value custom type (e.g. a local ObjectCentricState sent to a
        # remote-module primitive) carries a registered codec tag, not a handle.
        decoded, value = decode_registered_codec(obj)
        if decoded:
            return value
        return {key: decode_ref(value, registry) for key, value in obj.items()}
    if isinstance(obj, list):
        return [decode_ref(value, registry) for value in obj]
    return obj


def _resolve_getattr_target(target: Any, name: str, registry: _HandleRegistry) -> Any:
    """Resolve a getattr target and enforce the allowlist for *name*.

    A target is either a whitelisted module reference (``{"__module__": short_name}``)
    or a registry handle (``{"__handle__": id}``). The attribute *name* is checked
    against the per-module or per-type allowlist BEFORE the attribute is read, so only
    the public planner API and safe domain members are ever reachable. See the allowlist
    comments above for why this must be an allowlist and not a denylist.
    """
    if isinstance(target, dict) and _MODULE_TAG in target:
        short = target[_MODULE_TAG]
        if short not in _REMOTE_MODULES:
            raise ValueError(f"Refusing access to non-whitelisted module: {short!r}")
        if name not in _REMOTE_MODULE_API[short]:
            raise ValueError(
                f"Refusing attribute {name!r} on module {short!r}; only the "
                "public planner API is exposed"
            )
        return _REMOTE_MODULES[short]
    obj = decode_ref(target, registry)
    for cls, allowed in _HANDLE_API:
        if isinstance(obj, cls):
            if name in allowed:
                return obj
            raise ValueError(
                f"Refusing attribute {name!r} on {type(obj).__name__} handle"
            )
    raise ValueError(f"No remote API exposed for {type(obj).__name__} handle")


def _resolve_call_target(target: Any, registry: _HandleRegistry) -> Any:
    """Resolve a call target, which must be a handle vetted by a prior getattr.

    Callable handles are only ever created by an allowlisted ``getattr`` (a
    module function, a domain class like CRVConfig, or a domain method), so a
    handle reaching ``call`` is already vetted. Module references are refused
    here: the agent must fetch a function via ``getattr`` (allowlist-checked)
    first.
    """
    if isinstance(target, dict) and _MODULE_TAG in target:
        raise ValueError("call target must be a handle obtained via getattr")
    return decode_ref(target, registry)


class _EnvServer(socketserver.ThreadingTCPServer):
    """TCP server holding the env config, auth token, and sandbox dir."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        env_config: dict[str, Any],
        token: str,
        sandbox_dir: Path,
        *,
        strict: bool = False,
        step_limit: int | None = None,
        usage_path: Path | None = None,
    ) -> None:
        super().__init__(("0.0.0.0", 0), _EnvRequestHandler)
        self.env_config = env_config
        self.token = token
        self.sandbox_dir = sandbox_dir
        self.strict = strict
        # Fallback evaluation step limit (fixed-count envs); None disables the
        # per-episode limit entirely. See _StepLimit.
        self.step_limit = step_limit
        self.usage = _UsageCounts(usage_path)
        # Fingerprints of every state a one-development-scene env produced, shared
        # by all connections (see VariableObjectCountEnv.share_visited_states).
        self.visited_states: set[str] = set()


class _EnvRequestHandler(socketserver.StreamRequestHandler):
    """Serves one client connection with its own fresh env instance."""

    server: _EnvServer

    def handle(self) -> None:
        logger.info("New connection from %s", self.client_address)
        self.server.usage.add_connection()
        # This connection's successful requests by command, for its closing log line.
        requests: Counter[str] = Counter()
        with _ENV_LIFECYCLE_LOCK:
            env = instantiate(OmegaConf.create(self.server.env_config))
            # Every env served to the agent is a synthesis env: one with held-out
            # instances refuses to load them (BaseEnv.restrict_to_synthesis). The
            # runner's evaluation env is built separately and is never restricted.
            if hasattr(env, "restrict_to_synthesis"):
                env.restrict_to_synthesis()
            if hasattr(env, "share_visited_states"):
                env.share_visited_states(self.server.visited_states)
            # Reset once so get_state/set_state/render work before the client
            # issues its own reset (mirrors the MCP server's env setup). A
            # one-development-scene env accepts only its own seed.
            scene = getattr(env, "development_scene", None)
            env.reset(seed=0 if scene is None else scene[0])
        self.server.usage.add_sizes(env, None, ok=True)
        # Per-connection handle table backing the remote-object proxy (used only
        # by the devectorize/vectorize/getattr/call commands).
        registry = _HandleRegistry()
        # Blackbox telemetry is recorded at the dispatch boundary (only agent
        # reset/step/set_state), so this init reset and the render/collision
        # save-restore bookkeeping never enter the stream. Host-side sink.
        telemetry_state = {"steps": 0, "ended": False}
        step_limit = (
            _StepLimit(fallback=self.server.step_limit)
            if self.server.step_limit is not None
            else None
        )
        try:
            for line in self.rfile:
                request = json.loads(line)
                # Constant-time compare; reject anything that is not a matching
                # str (compare_digest requires both operands be str/bytes).
                token = request.pop("token", None)
                if not isinstance(token, str) or not secrets.compare_digest(
                    token, self.server.token
                ):
                    logger.warning("Rejected request with bad token")
                    return
                if request["cmd"] == "close":
                    return
                # Errors from agent-controlled requests are reported back
                # over the wire (without traceback frames, which would leak
                # env source lines) rather than killing the connection. The
                # broad catch is intentional: any failure the agent triggers
                # must reach its test script as a message.
                try:
                    payload = _dispatch(
                        env,
                        request,
                        self.server.sandbox_dir,
                        registry,
                        strict=self.server.strict,
                        step_limit=step_limit,
                    )
                except Exception as exc:  # pylint: disable=broad-exception-caught
                    logger.error(
                        "Request %s failed:\n%s", request, traceback.format_exc()
                    )
                    payload = {"error": f"{type(exc).__name__}: {exc}"}
                    self.server.usage.add_sizes(env, request, ok=False)
                    self.server.usage.add_request(str(request.get("cmd")), ok=False)
                else:
                    _log_agent_op(request, payload, telemetry_state)
                    self.server.usage.add_sizes(env, request, ok=True)
                    self.server.usage.add_request(str(request["cmd"]), ok=True)
                    requests[str(request["cmd"])] += 1
                self.wfile.write(json.dumps(payload).encode("utf-8") + b"\n")
        finally:
            self.server.usage.flush()
            # Drop everything holding the env before collecting, so the collection
            # below actually finalizes it here. See _ENV_LIFECYCLE_LOCK.
            registry.clear()
            with _ENV_LIFECYCLE_LOCK:
                try:
                    env.close()
                except Exception:  # pylint: disable=broad-exception-caught
                    logger.warning("env.close() failed", exc_info=True)
                del env
                gc.collect()
            logger.info(
                "Connection from %s closed after %s",
                self.client_address,
                ", ".join(f"{n} {cmd}" for cmd, n in sorted(requests.items()))
                or "no requests",
            )


def _log_agent_op(
    request: dict[str, Any], payload: dict[str, Any], state: dict[str, Any]
) -> None:
    """Record an agent-dispatched env op for blackbox telemetry (no-op when off).

    Only reset/set_state/step commands are logged -- keyed on the request cmd, not
    the env method -- so the server's init reset and the render/collision
    save-restore never enter the stream. ``state`` holds this connection's episode
    counters; guarded so telemetry can never break the connection.
    """
    try:
        cmd = request.get("cmd")
        if cmd == "reset":
            state["steps"], state["ended"] = 0, False
            log_event(
                "reset",
                seed=request.get("seed"),
                options=request.get("options"),
                state=fingerprint(payload.get("obs")),
            )
        elif cmd == "set_state":
            state["steps"], state["ended"] = 0, False
            log_event("set_state", state=fingerprint(request.get("state")))
        elif cmd == "step":
            state["steps"] += 1
            terminal = bool(payload.get("terminated") or payload.get("truncated"))
            if terminal and not state["ended"]:
                state["ended"] = True
                log_event(
                    "episode_end",
                    terminated=bool(payload.get("terminated")),
                    truncated=bool(payload.get("truncated")),
                    num_steps=state["steps"],
                )
    except Exception:  # pylint: disable=broad-exception-caught
        pass  # telemetry must never break the connection


@dataclass
class _StepLimit:
    """One connection's evaluation step limit (neutral prompt only).

    Each agent episode is truncated once it reaches the step limit evaluation uses,
    so development episodes end where evaluation episodes do. The number itself is
    never reported; the agent sees only ``truncated=True``. A variable-count env's
    limit depends on the instance's object count (``max_steps_for_count``); any
    other env uses ``fallback``, the configured ``max_steps``.
    """

    fallback: int
    steps: int = 0
    limit: int | None = None

    def start(self, env: Any) -> None:
        """Begin an episode on *env* (just reset)."""
        if isinstance(env, VariableCountEnv):
            self.limit = env.max_steps_for_count(env.current_count)
        else:
            self.limit = self.fallback
        self.steps = 0

    def count_step(self) -> bool:
        """Count one step; return True once the episode has reached its limit."""
        self.steps += 1
        return self.limit is not None and self.steps >= self.limit


def _dispatch(
    env: Any,
    request: dict[str, Any],
    sandbox_dir: Path,
    registry: _HandleRegistry,
    *,
    strict: bool = False,
    step_limit: _StepLimit | None = None,
) -> dict[str, Any]:
    """Execute one decoded request against the env and encode the reply."""
    cmd = request["cmd"]
    if cmd == "reset":
        obs, info = env.reset(seed=request.get("seed"), options=request.get("options"))
        if step_limit is not None:
            step_limit.start(env)
        return {"obs": encode(obs), "info": encode(info)}
    if cmd == "step":
        obs, reward, terminated, truncated, info = env.step(decode(request["action"]))
        if step_limit is not None and step_limit.count_step():
            truncated = True
        return {
            "obs": encode(obs),
            "reward": float(reward),
            "terminated": bool(terminated),
            "truncated": bool(truncated),
            "info": encode(info),
        }
    if cmd == "render_state":
        return {
            "path": _render_state(
                env,
                sandbox_dir,
                request.get("seed", 42),
                request.get("state"),
                request.get("label", ""),
                request.get("object_count"),
            )
        }
    if strict:
        raise ValueError(
            f"Command {cmd!r} is unavailable in strict blackbox mode; "
            "only reset, step, and render_state are exposed"
        )
    if cmd == "get_state":
        return {"state": encode(env.get_state())}
    if cmd == "set_state":
        env.set_state(decode(request["state"]))
        return {"ok": True}
    if cmd == "check_action_collision":
        collision = check_action_collision(
            env, decode(request["state"]), decode(request["action"])
        )
        return {"collision": bool(collision)}
    # Remote-object proxy commands. They use the handle-aware encode_ref/
    # decode_ref (NOT the plain encode/decode above) so host-side domain objects
    # can be used from the sandbox by reference.
    if cmd == "devectorize":
        ocs = env.observation_space.devectorize(decode_ref(request["obs"], registry))
        return {"result": encode_ref(ocs, registry)}
    if cmd == "vectorize":
        vec = env.observation_space.vectorize(decode_ref(request["state"], registry))
        return {"result": encode_ref(vec, registry)}
    if cmd == "getattr":
        name = request["name"]
        target = _resolve_getattr_target(request["target"], name, registry)
        return {"result": encode_ref(getattr(target, name), registry)}
    if cmd == "call":
        target = _resolve_call_target(request["target"], registry)
        args = decode_ref(request.get("args", []), registry)
        kwargs = decode_ref(request.get("kwargs", {}), registry)
        return {"result": encode_ref(target(*args, **kwargs), registry)}
    raise ValueError(f"Unknown command: {cmd!r}")


def _render_state(
    env: Any,
    sandbox_dir: Path,
    seed: int,
    state: list[float] | dict[str, Any] | None,
    label: str,
    object_count: int | None = None,
) -> str:
    """Render a state to a PNG under ``mcp_renders/``; return the relative path.

    Mirrors the in-container render_state MCP tool, but runs on the host where the
    environment source and render code live. The PNG lands in the bind-mounted sandbox
    dir so the container sees it too. Saves and restores the connection's env state so
    the render leaves no side effect (render_state_fn does its own internal
    get_state/set_state/restore from the state we pass it).
    """
    saved = env.get_state()
    try:
        if state is not None:
            # A variable-count env sends its state as a tagged object-centric payload;
            # a fixed-count env sends a flat list of floats.
            env_state = (
                decode(state)
                if isinstance(state, dict)
                else np.array(state, dtype=np.float32)
            )
            stem = "state_custom"
        else:
            options = (
                {"object_count": object_count} if object_count is not None else None
            )
            env.reset(seed=seed, options=options)
            env_state = env.get_state()
            stem = f"state_seed{seed}"
        if label:
            stem += f"_{safe_label(label)}"

        with _RENDER_LOCK:
            frame = render_state_fn(env, env_state)
        out_dir = sandbox_dir / "mcp_renders"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = unique_path(out_dir, stem)
        iio.imwrite(str(out), frame)
        return str(out.relative_to(sandbox_dir))
    finally:
        env.set_state(saved)


def main() -> None:
    """Parse CLI args and serve forever."""
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--env-config", required=True, help="Path to JSON file with Hydra env config"
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Expose only the generic reset/step blackbox API",
    )
    parser.add_argument(
        "--step-limit",
        type=int,
        default=None,
        help="Truncate each episode at the evaluation step limit; the value is the "
        "limit for fixed-count envs",
    )
    parser.add_argument(
        "--token", required=True, help="Auth token required on every request"
    )
    parser.add_argument(
        "--port-file", required=True, help="File to write the chosen port to"
    )
    parser.add_argument(
        "--sandbox-dir",
        required=True,
        help="Sandbox dir where render PNGs and approach.py live",
    )
    parser.add_argument(
        "--usage-file",
        default=None,
        help="JSON file the agent's request counts are written to",
    )
    args = parser.parse_args()

    env_config = json.loads(Path(args.env_config).read_text(encoding="utf-8"))

    # Fail fast on a bad config or unserializable spaces before serving.
    env = instantiate(OmegaConf.create(env_config))
    serialize_space(env.observation_space)
    serialize_space(env.action_space)
    env.close()

    server = _EnvServer(
        env_config,
        args.token,
        Path(args.sandbox_dir),
        strict=args.strict,
        step_limit=args.step_limit,
        usage_path=Path(args.usage_file) if args.usage_file else None,
    )
    port = server.server_address[1]

    # env_server_running ends the run with SIGTERM: write the final request counts
    # first. Every request a client got a reply for is already counted.
    def _stop(_signum: int, _frame: Any) -> None:
        server.usage.flush()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _stop)
    Path(args.port_file).write_text(str(port), encoding="utf-8")
    logger.info("Serving env %s on port %d", env_config.get("_target_"), port)
    server.serve_forever()


if __name__ == "__main__":
    main()
