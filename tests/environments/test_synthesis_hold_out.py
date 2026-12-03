"""The agent cannot reach object counts outside ``design_counts`` while it develops.

With ``hold_out_from_synthesis=True`` and the env server's ``restrict_to_synthesis``
call, every variable-count family refuses any count outside its design counts: by
pinned count, by initial state, by set_state and through rendering. The same checks
run against each family, then once through the real env server and client.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from gymnasium.spaces import Box

from robocode.approaches.agentic_approach import AgenticApproach
from robocode.environments.pr2_tamp_blocked_variable_count_env import (
    PR2BlockedVariableCountEnv,
)
from robocode.environments.pr2_tamp_variable_count_env import (
    PR2PackedVariableCountEnv,
)
from robocode.environments.rovers_variable_count_env import RoversVariableCountEnv
from robocode.environments.variable_count import VariableCountEnv
from robocode.environments.variable_object_count_env import VariableObjectCountEnv
from robocode.utils.backends import DEFAULT_BACKEND_CFG
from robocode.utils.env_client import BlackboxEnv
from robocode.utils.env_client import _decode as client_decode
from robocode.utils.env_server import encode, env_server_running, serialize_space

REFUSED = "not available during development"

OBSTRUCTION2D: dict[str, Any] = {
    "_target_": "robocode.environments.variable_object_count_env."
    "VariableObjectCountEnv",
    "constant_object_env_path": "kinder.envs.kinematic2d.obstruction2d:Obstruction2DEnv",
    "count_kwarg": "num_obstructions",
    "count_object_prefix": "obstruction",
    "design_counts": [0, 1],
    "eval_counts": [0, 1, 2, 3],
    "bilevel_env_name": "obstruction2d",
}

# (build env, design counts, a held-out evaluation count, a count never configured)
FAMILIES: dict[str, tuple[Callable[..., VariableCountEnv], int, int]] = {
    "kinder": (
        lambda **kw: VariableObjectCountEnv(
            **{k: v for k, v in OBSTRUCTION2D.items() if k != "_target_"}, **kw
        ),
        3,
        5,
    ),
    "rovers": (
        lambda **kw: RoversVariableCountEnv(
            design_counts=[1, 2], eval_counts=[1, 2, 3], **kw
        ),
        3,
        5,
    ),
    "pr2blocked": (
        lambda **kw: PR2BlockedVariableCountEnv(
            design_counts=[0, 1], eval_counts=[0, 1, 2], **kw
        ),
        2,
        4,
    ),
    "pr2packed": (
        lambda **kw: PR2PackedVariableCountEnv(
            design_counts=[1, 2], eval_counts=[1, 2, 3], **kw
        ),
        3,
        5,
    ),
}


def _refusal(call: Callable[[], Any]) -> str:
    with pytest.raises(ValueError, match=REFUSED) as info:
        call()
    return str(info.value)


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_restricted_env_refuses_every_other_count(family: str) -> None:
    """Pinned counts, initial states and set_state all stop at the design counts."""
    build, held_out, unconfigured = FAMILIES[family]
    twin = build()
    env = build(hold_out_from_synthesis=True)
    try:
        held_out_state, _ = twin.reset(seed=3, options={"object_count": held_out})
        design_state, _ = twin.reset(seed=3, options={"object_count": 1})
        # Built before restricting, so the check must not rely on an empty cache.
        env.reset(seed=0, options={"object_count": held_out})
        env.restrict_to_synthesis()

        messages = []
        for count in (held_out, unconfigured):
            with pytest.raises(ValueError, match=REFUSED) as refused:
                env.reset(seed=0, options={"object_count": count})
            messages.append(str(refused.value))
        _refusal(lambda: env.reset(seed=0, options={"init_state": held_out_state}))
        _refusal(lambda: env.set_state(held_out_state))
        # One wording for every refused count, so probing count by count does not
        # reveal which ones the evaluation uses.
        assert re.sub(r"\d+", "", messages[0].split(";")[0]) == re.sub(
            r"\d+", "", messages[1].split(";")[0]
        )
        assert str(env.eval_counts) not in " ".join(messages)

        for count in env.design_counts:
            _, info = env.reset(seed=0, options={"object_count": count})
            assert info["object_count"] == count
        for seed in range(5):
            assert env.reset(seed=seed)[1]["object_count"] in env.design_counts
        env.set_state(design_state)
        assert env.current_count == 1
        env.reset(seed=0, options={"init_state": design_state})
        assert env.current_count == 1
    finally:
        twin.close()
        env.close()


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_hold_out_needs_both_the_setting_and_the_server_call(family: str) -> None:
    """Off by default; and an env the server never restricts (evaluation) is open."""
    build, held_out, _ = FAMILIES[family]
    default = build()
    unrestricted = build(hold_out_from_synthesis=True)
    try:
        default.restrict_to_synthesis()
        assert (
            default.reset(seed=0, options={"object_count": held_out})[1]["object_count"]
            == held_out
        )
        for count in unrestricted.eval_counts:
            _, info = unrestricted.reset(seed=0, options={"object_count": count})
            assert info["object_count"] == count
    finally:
        default.close()
        unrestricted.close()


def test_kinder_state_of_unconfigured_size_is_refused() -> None:
    """A hand-built state of a size no backend exists for is refused the same way."""
    twin = VariableObjectCountEnv(
        **{
            **{k: v for k, v in OBSTRUCTION2D.items() if k != "_target_"},
            "eval_counts": [0, 1, 4],
        }
    )
    env = FAMILIES["kinder"][0](hold_out_from_synthesis=True)
    try:
        state, _ = twin.reset(seed=0, options={"object_count": 4})
        env.restrict_to_synthesis()
        message = _refusal(lambda: env.set_state(state))
        assert "known prefixed counts" not in message
    finally:
        twin.close()
        env.close()


# ---------------------------------------------------------------------------
# Through the real env server and the client the agent's scripts use
# ---------------------------------------------------------------------------


def test_server_and_client_cannot_reach_other_counts(tmp_path: Path) -> None:
    """Every agent-facing route in strict mode is refused for a held-out count."""
    config = {**OBSTRUCTION2D, "hold_out_from_synthesis": True}
    twin = VariableObjectCountEnv(
        **{k: v for k, v in OBSTRUCTION2D.items() if k != "_target_"}
    )
    held_out_state, _ = twin.reset(seed=3, options={"object_count": 3})
    sandbox_dir = tmp_path / "sandbox"
    sandbox_dir.mkdir()
    (sandbox_dir / "approach.py").write_text(
        "import numpy as np\n"
        "class GeneratedApproach:\n"
        "    def __init__(self, action_space, observation_space, primitives):\n"
        "        self._zero = np.zeros(action_space.shape, dtype=action_space.dtype)\n"
        "    def reset(self, state, info):\n"
        "        pass\n"
        "    def get_action(self, state):\n"
        "        return self._zero\n"
    )
    try:
        with env_server_running(json.dumps(config), sandbox_dir, strict=True) as (
            port,
            token,
        ):
            meta = {
                "host": "127.0.0.1",
                "port": port,
                "token": token,
                "observation_space": serialize_space(twin.observation_space),
                "action_space": serialize_space(twin.action_space),
                "max_steps": 5,
                "strict": True,
            }
            with BlackboxEnv(meta, sandbox_root=sandbox_dir) as client:
                for count in (3, 5):
                    with pytest.raises(RuntimeError, match=REFUSED):
                        client.reset(seed=0, options={"object_count": count})
                    with pytest.raises(RuntimeError, match=REFUSED):
                        client.render_state(seed=0, object_count=count)
                    with pytest.raises(RuntimeError, match=REFUSED):
                        client.render_policy(seed=0, max_steps=2, object_count=count)
                # A held-out-size state as the agent's scripts hold one (decoded by
                # the client), e.g. hand-built from a smaller observation.
                as_agent_holds_it = client_decode(encode(held_out_state))
                with pytest.raises(RuntimeError, match=REFUSED):
                    client.render_state(state=as_agent_holds_it)
                # The design counts still work after the refusals.
                for count in (0, 1):
                    _, info = client.reset(seed=0, options={"object_count": count})
                    assert info["object_count"] == count
                    path = client.render_state(object_count=count)
                    assert (sandbox_dir / path).exists()
                frames = client.render_policy(seed=0, max_steps=2, object_count=1)
                assert len(frames) == 3  # the reset and two steps
        usage = json.loads((tmp_path / "env_server_usage.json").read_text())
        # Two direct resets plus the two render_policy rollouts, which reset too.
        assert usage["failed"]["reset"] == 4
        assert usage["failed"]["render_state"] == 3
        # The size log: only design counts were built or handed out, and each
        # refused request is logged with the size it asked for.
        sizes = usage["sizes"]
        assert set(sizes["built"]) <= {0, 1}
        assert sizes["served"] == {"0": 1, "1": 2}
        assert sizes["refused"] == {"3": 3, "5": 3, "state": 1}
    finally:
        twin.close()


def test_size_log_records_what_was_built(tmp_path: Path) -> None:
    """Without the hold-out the log shows the larger size: it reads the env itself."""
    twin = VariableObjectCountEnv(
        **{k: v for k, v in OBSTRUCTION2D.items() if k != "_target_"}
    )
    sandbox_dir = tmp_path / "sandbox"
    sandbox_dir.mkdir()
    try:
        with env_server_running(
            json.dumps(OBSTRUCTION2D), sandbox_dir, strict=True
        ) as (
            port,
            token,
        ):
            meta = {
                "host": "127.0.0.1",
                "port": port,
                "token": token,
                "observation_space": serialize_space(twin.observation_space),
                "action_space": serialize_space(twin.action_space),
                "max_steps": 5,
                "strict": True,
            }
            with BlackboxEnv(meta, sandbox_root=sandbox_dir) as client:
                client.reset(seed=0, options={"object_count": 3})
        sizes = json.loads((tmp_path / "env_server_usage.json").read_text())["sizes"]
        assert 3 in sizes["built"]
        assert sizes["served"] == {"3": 1}
        assert not sizes["refused"]
    finally:
        twin.close()


# ---------------------------------------------------------------------------
# A hold-out is only claimed where it is enforced: strict black box
# ---------------------------------------------------------------------------


def _approach_args(**overrides: Any) -> dict[str, Any]:
    space = Box(-1.0, 1.0, (2,), dtype=np.float32)
    args: dict[str, Any] = {
        "action_space": space,
        "observation_space": space,
        "seed": 0,
        "primitives": {},
        "backend": DEFAULT_BACKEND_CFG,
        "container_backend": "docker",
        "blackbox": True,
        "blackbox_strict": True,
        "env_cfg": json.dumps({**OBSTRUCTION2D, "hold_out_from_synthesis": True}),
        "mcp_tools": (),
        "max_steps": 1000,
        "eval_timeout": 600.0,
        "prompt_style": "neutral",
    }
    args.update(overrides)
    return args


def test_hold_out_is_accepted_in_strict_black_box() -> None:
    """Strict black box is the one mode where the server sees every instance."""
    AgenticApproach(**_approach_args())


@pytest.mark.parametrize(
    "mode",
    [{"blackbox_strict": False}, {"blackbox": False, "blackbox_strict": False}],
)
def test_hold_out_outside_strict_black_box_is_rejected(mode: dict[str, Any]) -> None:
    """Elsewhere the agent can build the env itself, so the run must not start."""
    with pytest.raises(ValueError, match="only in strict black box"):
        AgenticApproach(**_approach_args(prompt_style="legacy", **mode))
    off = json.dumps({**OBSTRUCTION2D, "hold_out_from_synthesis": False})
    AgenticApproach(**_approach_args(prompt_style="legacy", env_cfg=off, **mode))
