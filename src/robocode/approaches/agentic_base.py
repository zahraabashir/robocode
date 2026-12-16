"""Shared base for approaches that run a sandboxed coding agent.

``GeneratedProgramApproach`` holds the machinery common to the generalized
``AgenticApproach`` (one ``train()`` run produces a policy evaluated over every
seed) and the per-instance ``AgenticPerInstanceApproach`` (a fresh sandbox per
eval seed): the constructor config, the sandbox-running core (``_run_sandbox``),
loading the produced ``GeneratedApproach``, and delegating the episode lifecycle
to that loaded program.

Subclasses choose the *lifecycle*, not the implementation: ``AgenticApproach``
implements ``train()``; ``AgenticPerInstanceApproach`` implements
``solve_instance()``. Keeping the lifecycles in separate classes (rather than one
class that does both) is deliberate, so the generalized baseline cannot be broken
by changes to the per-instance path.
"""

import json
import logging
import sys
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from typing import Any, TypeVar

from gymnasium.spaces import Space
from omegaconf import DictConfig
from relational_structs.spaces import ObjectCentricStateSpace

from robocode import prompts
from robocode.approaches.base_approach import BaseApproach
from robocode.primitive_descriptions import format_primitives_description
from robocode.primitives import blackbox_primitive_manifest
from robocode.utils.apptainer_sandbox import ApptainerSandboxConfig
from robocode.utils.backends import create_backend
from robocode.utils.docker_sandbox import DockerSandboxConfig, container_python
from robocode.utils.env_server import (
    ENV_CLIENT_SRC,
    env_server_running,
    serialize_space,
    write_env_spaces,
)
from robocode.utils.episode import load_generated_approach
from robocode.utils.json_dict_space import JSONDictSpace
from robocode.utils.native_binaries import list_set_aside_native_binaries
from robocode.utils.rate_limit import run_with_rate_limit_retry
from robocode.utils.sandbox import SandboxConfig
from robocode.utils.sandbox_types import (
    GenerationMetrics,
    SandboxResult,
    resolve_container_backend,
)
from robocode.utils.strict_blackbox import check_host_simulators

logger = logging.getLogger(__name__)

PROMPT_STYLES = ("legacy", "neutral")
# The neutral prompt names no runtime limit, so evaluation should only stop
# programs that hang: a cutoff below this is a hidden budget the agent never heard.
NEUTRAL_MIN_EVAL_TIMEOUT_S = 600.0

_ObsType = TypeVar("_ObsType")
_ActType = TypeVar("_ActType")


def _holds_out_from_synthesis(env_cfg: str | None) -> bool:
    """Whether the env config asks to keep held-out instances from the agent."""
    if env_cfg is None:
        return False
    return bool(json.loads(env_cfg).get("hold_out_from_synthesis", False))


class GeneratedProgramApproach(BaseApproach[_ObsType, _ActType]):
    """Base for approaches whose policy is a sandbox-agent-written program."""

    def __init__(
        self,
        action_space: Space[_ActType],
        observation_space: Space[_ObsType],
        seed: int,
        primitives: dict[str, Callable[..., Any]],
        backend: DictConfig,  # Hydra backend config (backend name, model, etc.)
        env_description_path: str | None = None,
        max_budget_usd: float = 20.0,
        max_turns: int = 0,
        output_dir: str = ".",
        load_dir: str | None = None,
        use_docker: bool = False,
        container_backend: str | None = None,
        geometry_prompt: bool = False,
        modular_code_prompt: bool = False,
        token_budget_prompt: bool = False,
        search_advice_prompt: bool = True,
        mcp_tools: tuple[str, ...] = (),
        max_output_tokens: int = 16384,
        autocompact_pct: int = 80,
        blackbox: bool = False,
        blackbox_strict: bool = False,
        telemetry: bool = False,
        env_cfg: str | None = None,
        max_steps: int | None = None,
        eval_timeout: float = 30.0,
        prompt_style: str = "legacy",
        neutral_time_limit_s: float | None = None,
        neutral_speed_prompt: bool = False,
        simulators: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            action_space,
            observation_space,
            seed,
            primitives,
            env_description_path,
        )
        self._backend_cfg = backend
        self._backend = create_backend(backend)
        self._model = backend["model"]
        self._effort = backend.get("effort", "")
        self._max_budget_usd = max_budget_usd
        self._max_turns = max_turns
        self._output_dir = Path(output_dir)
        self._load_dir = Path(load_dir) if load_dir is not None else None
        self._container_backend = resolve_container_backend(
            container_backend, use_docker
        )
        self._geometry_prompt = geometry_prompt
        self._modular_code_prompt = modular_code_prompt
        self._token_budget_prompt = token_budget_prompt
        self._search_advice_prompt = search_advice_prompt
        self._mcp_tools = mcp_tools
        self._max_output_tokens = max_output_tokens
        self._autocompact_pct = autocompact_pct
        self._blackbox = blackbox
        self._blackbox_strict = blackbox_strict
        self._telemetry = telemetry
        # A variable-count env hands the program an ObjectCentricState (not a vector);
        # the prompt then documents the object-centric API instead of vector/devectorize.
        self._object_centric = isinstance(observation_space, ObjectCentricStateSpace)
        # A plain-dict observation (e.g. Virtual Tools); the prompt then documents it
        # as a dict laid out by the env description, rendered via env.render_state.
        self._dict_obs = isinstance(observation_space, JSONDictSpace)
        self._env_cfg = env_cfg
        self._max_steps = max_steps
        self._eval_timeout = eval_timeout
        if blackbox:
            if env_cfg is None:
                raise ValueError("blackbox mode requires env_cfg")
            # Fail fast on spaces the blackbox protocol cannot serialize.
            serialize_space(action_space)
            serialize_space(observation_space)
            if self._container_backend == "local":
                logger.warning(
                    "blackbox with the local backend is best-effort only: "
                    "the OS sandbox cannot prevent reading env source from "
                    "the host filesystem"
                )
        if blackbox_strict:
            if not blackbox:
                raise ValueError("blackbox_strict requires blackbox=true")
            if self._container_backend not in ("docker", "apptainer"):
                raise ValueError(
                    "blackbox_strict requires container_backend=docker or apptainer"
                )
            if self._primitives:
                raise ValueError(
                    "blackbox_strict exposes no primitives; configure primitives=[]"
                )
            # Docker's strict firewall admits the local model server's port
            # (ROBOCODE_FIREWALL_MODEL_PORT); Apptainer's broker has no route.
            if (
                self._model.split("/", 1)[0] in ("ollama", "vllm")
                and self._container_backend == "apptainer"
            ):
                raise ValueError(
                    "blackbox_strict on apptainer does not expose host-side model "
                    "servers; use container_backend=docker"
                )
        # Held-out instances can be kept from the agent only where every instance it
        # reaches comes from the host env server, i.e. strict black box. Elsewhere it
        # can build the env from source, or reach the server's env object (getattr/call)
        # and lift the check, so a run would claim a hold-out it did not have.
        if _holds_out_from_synthesis(env_cfg) and not blackbox_strict:
            raise ValueError(
                "hold_out_from_synthesis is enforced only in strict black box; set "
                "blackbox=true blackbox_strict=true, or set the environment's "
                "hold_out_from_synthesis=false"
            )
        if prompt_style not in PROMPT_STYLES:
            raise ValueError(
                f"prompt_style must be one of {PROMPT_STYLES}, got {prompt_style!r}"
            )
        self._neutral = prompt_style == "neutral"
        self._neutral_time_limit_s = neutral_time_limit_s
        self._neutral_speed_prompt = neutral_speed_prompt
        if not self._neutral and (
            neutral_time_limit_s is not None or neutral_speed_prompt
        ):
            raise ValueError(
                "neutral_time_limit_s and neutral_speed_prompt add sentences to "
                "prompt_style=neutral only; the legacy prompt has its own time limit"
            )
        if neutral_time_limit_s is not None:
            if neutral_time_limit_s <= 0:
                raise ValueError(
                    f"neutral_time_limit_s must be positive, got {neutral_time_limit_s}"
                )
            if neutral_time_limit_s > eval_timeout:
                raise ValueError(
                    f"neutral_time_limit_s={neutral_time_limit_s:g} states more time "
                    f"than evaluation allows (eval_timeout={eval_timeout:g})"
                )
        if self._neutral:
            if not blackbox_strict:
                raise ValueError(
                    "prompt_style=neutral is defined for the strict blackbox only; "
                    "set blackbox=true blackbox_strict=true"
                )
            if self.per_instance:
                raise ValueError(
                    "prompt_style=neutral is defined for generalized runs only, not "
                    "per-instance runs"
                )
            if max_steps is None:
                raise ValueError("prompt_style=neutral requires max_steps")
            if (
                neutral_time_limit_s is None
                and eval_timeout < NEUTRAL_MIN_EVAL_TIMEOUT_S
            ):
                logger.warning(
                    "prompt_style=neutral states no runtime limit, but eval_timeout=%s "
                    "s stops programs early; the neutral protocol uses eval_timeout=%g "
                    "as a safety cap only.",
                    eval_timeout,
                    NEUTRAL_MIN_EVAL_TIMEOUT_S,
                )
        self._simulators = simulators
        if simulators:
            if not self._neutral:
                raise ValueError(
                    "simulators=true is defined for prompt_style=neutral only; the "
                    "legacy prompt says that no simulator is installed"
                )
            if self._container_backend != "docker":
                raise ValueError(
                    "simulators=true needs the strict Docker image that has them; use "
                    "container_backend=docker"
                )
            check_host_simulators()
        self._generated: Any = None
        # Native binaries moved out of the sandbox before scoring because the host
        # cannot load them (see robocode.utils.native_binaries); None until loaded.
        self.set_aside_native_binaries: list[str] | None = None
        self.total_cost_usd: float | None = None
        self.generation_metrics: GenerationMetrics | None = None

    def _build_agentic_prompts(
        self,
        *,
        per_instance_seed: int | None = None,
        per_instance_count: int | None = None,
    ) -> tuple[str, str, dict[str, Path]]:
        """Assemble the (task prompt, system prompt, init files) for one run.

        Shared by the generalized ``train()`` (``per_instance_seed=None``) and
        per-instance ``solve_instance()`` (a concrete seed); the seed -- and, for a
        variable-count env, ``per_instance_count`` -- name the target instance in the
        system prompt's goal so the agent develops against the same instance it is
        scored on, and add a budget-stewardship note to the task prompt. If we have an
        env description it is inlined; otherwise the agent is asked to read source files.
        ``prompt_style=neutral`` swaps in the fact-only strict-blackbox prompts.
        """
        if self._neutral:
            return self._build_neutral_prompts(per_instance_seed)
        primitives_desc = format_primitives_description(
            list(self._primitives),
            blackbox=self._blackbox,
            object_centric=self._object_centric,
        )
        primitives_desc += prompts.build_mcp_tool_lines(
            mcp_tools=self._mcp_tools,
            backend_name=self._backend_cfg["backend"],
            blackbox=self._blackbox,
            object_centric=self._object_centric,
            blackbox_strict=self._blackbox_strict,
            dict_obs=self._dict_obs,
        )

        python_exe = (
            container_python(self._blackbox_strict)
            if self._container_backend != "local"
            else sys.executable
        )
        interface_spec = prompts.build_interface_spec(
            class_interface=prompts.AGENTIC_CLASS_INTERFACE,
            run_commands=prompts.AGENTIC_RUN_COMMANDS,
            python_executable=python_exe,
            primitives_description=primitives_desc,
            blackbox=self._blackbox,
            object_centric=self._object_centric,
        )

        env_description: str | None = None
        if self._env_description_path is not None:
            env_description = Path(self._env_description_path).read_text(
                encoding="utf-8"
            )
        prompt = prompts.build_agentic_prompt(
            blackbox=self._blackbox,
            interface_spec=interface_spec,
            geometry=self._geometry_prompt,
            modular_code=self._modular_code_prompt,
            env_description=env_description,
            per_instance_seed=per_instance_seed,
            object_centric=self._object_centric,
            blackbox_strict=self._blackbox_strict,
            dict_obs=self._dict_obs,
        )

        system_prompt = prompts.build_system_prompt(
            intro=(
                prompts.AGENTIC_INTRO_BLACKBOX
                if self._blackbox
                else prompts.AGENTIC_INTRO
            ),
            blackbox=self._blackbox,
            backend_name=self._backend_cfg["backend"],
            timeout=self._eval_timeout,
            token_budget=self._token_budget_prompt,
            mcp_tools=self._mcp_tools,
            object_centric=self._object_centric,
            blackbox_strict=self._blackbox_strict,
            per_instance_seed=per_instance_seed,
            per_instance_count=per_instance_count,
            dict_obs=self._dict_obs,
            search_advice=self._search_advice_prompt,
        )
        init_files: dict[str, Path] = {}
        if self._blackbox:
            init_files["env_client.py"] = ENV_CLIENT_SRC
        return prompt, system_prompt, init_files

    def _build_neutral_prompts(
        self, per_instance_seed: int | None
    ) -> tuple[str, str, dict[str, Path]]:
        """The neutral (task prompt, system prompt, init files) for one run."""
        assert per_instance_seed is None  # per-instance runs rejected in __init__
        env_description: str | None = None
        if self._env_description_path is not None:
            env_description = Path(self._env_description_path).read_text(
                encoding="utf-8"
            )
        backend_name = self._backend_cfg["backend"]
        prompt = prompts.build_neutral_task_prompt(
            python_executable=container_python(self._blackbox_strict),
            object_centric=self._object_centric,
            env_description=env_description,
            mcp_tools=self._mcp_tools,
            backend_name=backend_name,
            dict_obs=self._dict_obs,
            simulators=self._simulators,
        )
        system_prompt = prompts.build_neutral_system_prompt(
            backend_name=backend_name,
            time_limit_s=self._neutral_time_limit_s,
            speed=self._neutral_speed_prompt,
        )
        return prompt, system_prompt, {"env_client.py": ENV_CLIENT_SRC}

    def _run_sandbox(
        self,
        *,
        sandbox_dir: Path,
        prompt: str,
        system_prompt: str,
        max_budget_usd: float,
        init_files: dict[str, Path],
    ) -> SandboxResult:
        """Build the sandbox config, run the agent, and return its result.

        Shared by the generalized ``train()`` and the per-instance
        ``solve_instance()``: only the prompts, sandbox dir, and budget differ
        between callers. When ``self._blackbox`` is set, the live env server runs
        for the duration of the agent session.
        """
        docker_config: DockerSandboxConfig | None = None
        apptainer_config: ApptainerSandboxConfig | None = None
        config: SandboxConfig | None = None

        if self._container_backend == "docker":
            docker_config = DockerSandboxConfig(
                sandbox_dir=sandbox_dir,
                init_files=init_files,
                output_filename="approach.py",
                prompt=prompt,
                system_prompt=system_prompt,
                model=self._model,
                effort=self._effort,
                max_budget_usd=max_budget_usd,
                max_turns=self._max_turns,
                primitive_names=tuple(self._primitives),
                mcp_tools=self._mcp_tools,
                max_output_tokens=self._max_output_tokens,
                autocompact_pct=self._autocompact_pct,
                blackbox=self._blackbox,
                telemetry=self._telemetry,
                blackbox_strict=self._blackbox_strict,
                neutral_prompt=self._neutral,
                simulators=self._simulators,
            )
            sandbox_logger = logging.getLogger("robocode.utils.docker_sandbox")
        elif self._container_backend == "apptainer":
            apptainer_config = ApptainerSandboxConfig(
                sandbox_dir=sandbox_dir,
                init_files=init_files,
                output_filename="approach.py",
                prompt=prompt,
                system_prompt=system_prompt,
                model=self._model,
                effort=self._effort,
                max_budget_usd=max_budget_usd,
                max_turns=self._max_turns,
                primitive_names=tuple(self._primitives),
                mcp_tools=self._mcp_tools,
                max_output_tokens=self._max_output_tokens,
                autocompact_pct=self._autocompact_pct,
                blackbox=self._blackbox,
                telemetry=self._telemetry,
                blackbox_strict=self._blackbox_strict,
                neutral_prompt=self._neutral,
            )
            sandbox_logger = logging.getLogger("robocode.utils.apptainer_sandbox")
        else:
            config = SandboxConfig(
                sandbox_dir=sandbox_dir,
                init_files=init_files,
                output_filename="approach.py",
                prompt=prompt,
                system_prompt=system_prompt,
                model=self._model,
                effort=self._effort,
                max_budget_usd=max_budget_usd,
                max_turns=self._max_turns,
                mcp_tools=self._mcp_tools,
                max_output_tokens=self._max_output_tokens,
                autocompact_pct=self._autocompact_pct,
                blackbox=self._blackbox,
                telemetry=self._telemetry,
                neutral_prompt=self._neutral,
            )
            sandbox_logger = logging.getLogger("robocode.utils.sandbox")

        # Write agent logs to a file in the sandbox directory.
        log_path = sandbox_dir / "agent_log.txt"
        file_handler = logging.FileHandler(log_path)
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s %(message)s", datefmt="%H:%M:%S")
        )
        sandbox_logger.addHandler(file_handler)
        try:
            with ExitStack() as stack:
                if self._blackbox:
                    assert self._env_cfg is not None  # validated in __init__
                    port, token = stack.enter_context(
                        env_server_running(
                            self._env_cfg,
                            sandbox_dir,
                            telemetry=self._telemetry,
                            strict=self._blackbox_strict,
                            # Neutral: episodes stop at the eval step limit.
                            step_limit=self._max_steps if self._neutral else None,
                        )
                    )
                    write_env_spaces(
                        sandbox_dir,
                        container_backend=self._container_backend,
                        port=port,
                        token=token,
                        observation_space=self._state_space,
                        action_space=self._action_space,
                        # Neutral: no step-limit number is given; the env server
                        # truncates each episode at its real limit instead.
                        max_steps=None if self._neutral else self._max_steps,
                        primitives_manifest=blackbox_primitive_manifest(
                            list(self._primitives)
                        ),
                        strict=self._blackbox_strict,
                    )
                if self._blackbox and apptainer_config is not None:
                    apptainer_config = replace(apptainer_config, env_server_port=port)
                result = run_with_rate_limit_retry(
                    docker_config,
                    config,
                    backend=self._backend,
                    apptainer_config=apptainer_config,
                )
        finally:
            sandbox_logger.removeHandler(file_handler)
            file_handler.close()
        return result

    def _load_generated(self, path: Path) -> None:
        """Load a GeneratedApproach class from the given file."""
        self._generated = load_generated_approach(
            path,
            self._action_space,
            self._state_space,
            self._primitives,
            strict_imports=self._blackbox_strict,
            simulators=self._simulators,
        )
        self.set_aside_native_binaries = list_set_aside_native_binaries(path.parent)

    def reset(self, state: _ObsType, info: dict[str, Any]) -> None:
        """Start a new episode."""
        super().reset(state, info)
        if self._generated is not None:
            self._generated.reset(state, info)

    def update(
        self,
        state: _ObsType,
        reward: float,
        done: bool,
        info: dict[str, Any],
    ) -> None:
        """Record the reward and next state following an action."""
        super().update(state, reward, done, info)
        if self._generated is not None and hasattr(self._generated, "update"):
            self._generated.update(state, reward, done, info)

    def _get_action(self) -> _ActType:
        # Never silently fall back to random: a random eval would propagate a
        # misleading 0 through the results as if the generated approach had been
        # measured. Fail loudly instead. Use approach=random for a random
        # baseline. A runtime error in the generated approach also propagates.
        if self._generated is None:
            raise RuntimeError(
                "No generated approach is loaded (the agent did not produce a "
                "usable approach.py). Refusing to evaluate a silent random "
                "policy; use approach=random for a random baseline."
            )
        return self._generated.get_action(self._last_state)
