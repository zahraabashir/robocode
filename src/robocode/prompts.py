"""Centralized prompt text and composition for the LLM-agent approaches.

Single source of truth for the instructions fed to the coding-agent backends
(``AgenticApproach``, ``AgenticCDLApproach``) and the non-agentic
``LLMGenPlanApproach``. Source-free, like ``primitive_specs``: it imports only
stdlib plus the already-centralized backend and MCP suffix constants, never the
env or primitives packages, so it stays safe to import on the host during
``train()``. Dynamic strings (the primitives description, env-description text,
the python-executable path, the eval-time budget) are passed in as arguments.

Two axes of variation are kept orthogonal and are NEVER expressed as near-copies:
- approach (agentic / CDL / genplan): legitimately different structural content,
  kept as separate fragments.
- blackbox vs non-blackbox: a small named delta selected by a ``blackbox`` bool.

Shared text lives in exactly one fragment; only the genuine difference gets its
own piece. The four agentic/CDL system prompts, for instance, share their
file-discipline and subagent boilerplate verbatim and differ only in a short
identity sentence and a blackbox-discovery clause, so they are composed from
fragments here rather than stored as four full strings.

The overall goal and the eval-time budget are stated once, at the top of the
system prompt (``generalization_goal``): generalize to any instance, or specialize
to one named instance, under the shared ``timeout``.
"""

from robocode.mcp import (
    MCP_TOOLS_SYSTEM_PROMPT_SUFFIX,
    MCP_TOOLS_SYSTEM_PROMPT_SUFFIX_BLACKBOX,
    MCP_TOOLS_SYSTEM_PROMPT_SUFFIX_JSON_DICT,
    MCP_TOOLS_SYSTEM_PROMPT_SUFFIX_OBJECT_CENTRIC,
    MCP_TOOLS_SYSTEM_PROMPT_SUFFIX_STRICT_BLACKBOX,
    mcp_tool_descriptions,
    mcp_tool_name_claude,
    mcp_tool_name_opencode,
)
from robocode.utils.backends import CLAUDE_PROMPT_SUFFIX, OPENCODE_PROMPT_SUFFIX
from robocode.utils.strict_blackbox import (
    STRICT_SIMULATORS,
    strict_allowlist_description,
)

# ---------------------------------------------------------------------------
# System prompt fragments (shared by AgenticApproach and AgenticCDLApproach)
# ---------------------------------------------------------------------------

# Identity sentence: the one part of the intro that genuinely differs by approach.
_AGENTIC_IDENTITY = "You are an expert at writing policies for gymnasium environments. "
_CDL_IDENTITY = (
    "You are an expert at writing purely imperative, feedforward policies for "
    "gymnasium environments. You decompose tasks into a fixed sequence of "
    "BEHAVIORS, where each behavior is a small, self-contained module with an "
    "explicit precondition, subgoal, and a deterministic policy body. "
)

# Blackbox-discovery clause, shared by both approaches' blackbox intros. No
# trailing punctuation: the per-approach tail supplies it.
_BLACKBOX_DISCOVERY = (
    "The environment is a black box: its source code is not available, so "
    "you will discover the dynamics, reward structure, and termination "
    "conditions empirically by interacting with a live environment instance"
)

# How the agent learns the dynamics and what it produces. Shared by both
# approaches; only the blackbox vs non-blackbox wording differs.
_LEARN_SOURCE = (
    "You will read environment source code, understand the dynamics, "
    "and write an optimal approach class. "
)
_LEARN_BLACKBOX = _BLACKBOX_DISCOVERY + ", and write an optimal approach class. "

# Version-control rule. Shared verbatim by the legacy and neutral system prompts:
# the approach-history and test-history tools replay these commits.
_VERSION_CONTROL = (
    "VERSION CONTROL: This directory is a git repo. After each meaningful "
    "change to approach.py or supporting modules, run "
    "`git add -A && git commit -m '<describe what you changed and why>'`. "
    "Commit often, do not batch everything into one final commit. "
    "You should commit the approach every time before you test it in the environment. "
)

# File-writing + version-control discipline. Byte-identical across all four
# agentic/CDL system prompts.
SYSTEM_FILE_DISCIPLINE = (
    "IMPORTANT: You MUST write ALL files (approach.py, test scripts, etc.) "
    "to the current working directory using RELATIVE paths only. "
    "Never use absolute paths when writing files. "
    "IMPORTANT: Write code often to approach.py as you iterate. You may be "
    "interrupted at any time, so you should make sure that approach.py is "
    "your best current attempt at all times. " + _VERSION_CONTROL
)

# Subagent guidance tails (identical across agentic and CDL). No trailing space:
# the optional extra tail (CDL token budget) or backend suffix begins with one.
SYSTEM_SUBAGENTS = (
    "Use subagents to explore source code in parallel, e.g. spawn "
    "subagents to read environment dynamics, reward functions, and object "
    "types simultaneously rather than sequentially."
)
SYSTEM_SUBAGENTS_BLACKBOX = (
    "Use subagents to run exploration experiments in parallel, e.g. spawn "
    "subagents to probe action effects, reward structure, and termination "
    "conditions simultaneously rather than sequentially; each test script "
    "gets its own fresh environment instance."
)

# Token-budget guidance appended to every system prompt. Leading space joins it
# to the subagent sentence above.
SYSTEM_TOKEN_BUDGET = (
    " TOKEN BUDGET: You have a limited output-token budget per turn. Be concise. "
    "Do NOT write lengthy prose reasoning about geometry or arithmetic — put "
    "all numerical calculations in code (Python scripts or inline print "
    "statements) and read the results. Your text should be SHORT: state what "
    "you will do, then immediately write code. Never narrate step-by-step "
    "arithmetic in text."
)

# Composed intros (single source of truth): per-approach identity + the shared
# learning clause; blackbox swaps only the learning clause.
AGENTIC_INTRO = _AGENTIC_IDENTITY + _LEARN_SOURCE
AGENTIC_INTRO_BLACKBOX = _AGENTIC_IDENTITY + _LEARN_BLACKBOX
CDL_INTRO = _CDL_IDENTITY + _LEARN_SOURCE
CDL_INTRO_BLACKBOX = _CDL_IDENTITY + _LEARN_BLACKBOX

# ---------------------------------------------------------------------------
# Shared body fragments (used by both agentic approaches)
# ---------------------------------------------------------------------------

# Appended to the interface spec in non-blackbox mode. Takes {python_executable}.
INSPECT_SOURCE_SUFFIX = """

You can also inspect the source code of any imported module to understand \
the environment's dynamics in detail (reward function, transition logic, \
termination conditions, etc.). To locate a module's source file:
```bash
{python_executable} -c "import some_module; print(some_module.__file__)"
```
Then read the source to inform your approach.\
"""

# How to interact with the live env server in blackbox mode. The observation-model
# slots ({get_state_comment}, {space_metadata}, {obs_conversion}) describe a
# fixed-length vector or a variable-count ObjectCentricState; {set_state_note} is
# empty for the monolithic approach and the behavior-precondition note for CDL. The
# strict blackbox fills the remaining slots with its reduced surface: {strict_note}
# and {import_rule} are otherwise empty, {snapshot_lines} drops get_state/set_state,
# and {helpers} replaces the primitives paragraph.
_BLACKBOX_INTERACTION_SPEC_TEMPLATE = """\
The environment is a BLACK BOX. You CANNOT read its source code; it is not \
available anywhere on this machine.{strict_note} A live environment server is \
running. Interact with it through `env_client.py` in your working directory:

```python
from env_client import make_env

env = make_env()  # fresh environment instance per call
obs, info = env.reset(seed=0)
obs, reward, terminated, truncated, info = env.step(action)
{snapshot_lines}env.close()
```

{space_metadata}

{helpers}

{obs_conversion}

Parallel test scripts are fine: every `make_env()` call creates an \
independent environment instance.{set_state_note}{import_rule}

CRITICAL: `approach.py` itself must NOT import `env_client`. It will be \
evaluated against the real environment by a separate harness that calls \
`reset(state, info)` and `get_action(state)` directly. Use `env_client` \
ONLY in test and exploration scripts.\
"""

# Snapshot lines of the code block above; absent under the strict blackbox.
_BB_SNAPSHOT_LINES = """\
state = env.get_state(){get_state_comment}
env.set_state(state)  # restore a snapshot
"""

# The {helpers} slot: the primitives proxy, or the strict statement of its absence.
_BB_PRIMITIVES_HELPER = """\
`env.make_primitives()` returns the SAME `primitives` dict the evaluation \
harness passes to `GeneratedApproach.__init__`. Use it in test scripts so \
they exercise the real primitives (env-dependent ones run on the host):

```python
from env_client import make_env

env = make_env()
primitives = env.make_primitives()
```\
"""
_STRICT_BB_HELPERS = (
    "Beyond `reset`, `step`, and `close`, `env` has no `get_state`/`set_state` "
    "snapshots and no collision checking; `env.make_primitives()` returns an empty "
    "dict, and the evaluation harness passes that same empty `primitives` to "
    "`GeneratedApproach.__init__`."
)

# The two strict-only slots.
_STRICT_BB_NOTE = (
    " No environment, simulator, robotics, or geometry libraries are installed "
    "either."
)


def _strict_bb_import_rule(simulators: bool = False) -> str:
    """The import allowlist, with the simulator packages if the run has them."""
    return (
        "\n\n`approach.py` may import only "
        f"{strict_allowlist_description(simulators)}. The frozen program is scored on "
        "the host, and every import reachable from `approach.py` is checked against "
        "that list first; any other import fails the run before scoring starts."
    )


_STRICT_BB_IMPORT_RULE = _strict_bb_import_rule()

# Obs-model-specific slots: a fixed-length vector (default) or a variable-count
# ObjectCentricState. The vector conversion helper is host-backed and withheld under
# the strict blackbox; the object-centric state is reconstructed locally, so only
# the mention of get_state changes there.
_BB_GET_STATE_COMMENT_VECTOR = "  # numpy snapshot of the full environment state"
# The space-metadata sentences without the step-limit claim; the neutral prompt
# states the per-episode limit separately (from reset info).
_SPACES_VECTOR = (
    "`env.observation_space` and `env.action_space` expose `shape`, `low`, "
    "`high`, `dtype`, and `sample()`; the same metadata is in `env_spaces.json`."
)
_ENV_MAX_STEPS_SENTENCE = (
    " `env.max_steps` is the episode step limit used at evaluation time."
)
_BB_SPACE_METADATA_VECTOR = _SPACES_VECTOR + _ENV_MAX_STEPS_SENTENCE
_BB_OBS_CONVERSION_VECTOR = (
    "You can also call `env.observation_space.devectorize(obs)` to get an "
    "object-centric view of an observation. It returns an `ObjectCentricState` "
    "with `get_object_names()`, `get_object_from_name(name)`, `get_objects(type)`, "
    "and `get(obj, feature)`; iterate objects via `get_objects(...)`, NOT "
    "`for obj in ocs`. Call `env.observation_space.vectorize(ocs)` to go back to a "
    "flat array. The evaluation harness passes the SAME `observation_space` to "
    "`GeneratedApproach`, so `observation_space.devectorize(obs)` works identically "
    "there, and `approach.py` can use it directly."
)
_STRICT_BB_OBS_VECTOR = (
    "Observations are fixed-length numpy arrays. There is no "
    "`devectorize`/`vectorize` helper and no feature-name metadata."
)
_BB_GET_STATE_COMMENT_OBJECT_CENTRIC = "  # a local ObjectCentricState"
_SPACES_OBJECT_CENTRIC = (
    "`env.observation_space` describes the objects, NOT a vector: `.types` lists the "
    "object types, `.type_features` maps each type to its feature names, and "
    "`.get_type(name)` fetches one; `env.action_space` exposes `shape`, `low`, "
    "`high`, `dtype`, and `sample()`. The same metadata is in `env_spaces.json`."
)
_BB_SPACE_METADATA_OBJECT_CENTRIC = _SPACES_OBJECT_CENTRIC + _ENV_MAX_STEPS_SENTENCE
_BB_OBS_CONVERSION_OBJECT_CENTRIC_TEMPLATE = (
    "{subjects} are `ObjectCentricState` objects (the number "
    "of objects VARIES between episodes), not fixed-length arrays. Read a state with "
    "`get_objects(type)`, `get_object_names()`, `get_object_from_name(name)`, and "
    "`get(obj, feature)`; iterate objects via `get_objects(...)`, NOT `for obj in "
    "ocs`, and never assume a fixed object count. The evaluation harness passes the "
    "SAME object-centric `observation_space` to `GeneratedApproach`, and the `state` "
    "it receives is the same `ObjectCentricState`."
)


# Dict-observation slots (JSONDictSpace): the observation is a plain dict whose layout
# the environment description documents, and it is rendered with env.render_state.
_BB_GET_STATE_COMMENT_JSON_DICT = "  # a dict, laid out like an observation"
_BB_SPACE_METADATA_JSON_DICT = (
    "`env.observation_space` is NOT a vector space: observations are plain Python "
    "dicts of JSON values (strings, numbers, booleans, lists, dicts), laid out as the "
    "environment description documents; `env.observation_space.description` "
    "summarizes the layout, and the same summary is in `env_spaces.json`. "
    "`env.action_space` exposes `shape`, `low`, `high`, `dtype`, and `sample()`. The "
    "environment description gives the episode's step limits."
)
_BB_OBS_JSON_DICT = (
    "Observations are dicts, not numpy arrays: read them by key. The evaluation "
    "harness passes the SAME dict to `GeneratedApproach` as `state`. To look at an "
    "observation, call `env.render_state(state=obs)` in a test script; it returns the "
    "path of a PNG, relative to your working directory."
)
# The neutral versions: the same facts, without the pointer to step limits (the
# neutral prompt names none) and without the "in a test script" suggestion.
_SPACES_JSON_DICT = (
    "`env.observation_space` is not a vector space: observations are plain Python "
    "dicts of JSON values (strings, numbers, booleans, lists, dicts), laid out as the "
    "environment description documents; `env.observation_space.description` "
    "summarizes the layout, and the same summary is in `env_spaces.json`. "
    "`env.action_space` exposes `shape`, `low`, `high`, `dtype`, and `sample()`."
)
_NEUTRAL_OBS_JSON_DICT = (
    "Observations are dicts, not numpy arrays. The evaluation harness passes the same "
    "dict to `GeneratedApproach` as `state`. `env.render_state(state=obs)` renders an "
    "observation as a PNG and returns its path, relative to your working directory."
)


def blackbox_interaction_spec(
    *,
    object_centric: bool = False,
    set_state_note: str = "",
    strict: bool = False,
    dict_obs: bool = False,
) -> str:
    """The black-box ``env_client`` interaction spec.

    For a variable-count env the observation is an ``ObjectCentricState``, so the spec
    describes the object-centric client space and access (no ``devectorize`` / vector
    layout) rather than a flat numpy observation. ``dict_obs`` (a ``JSONDictSpace``)
    describes a plain-dict observation instead, and takes precedence. ``strict`` keeps
    the same spec but drops the snapshot, primitives, and conversion helpers and adds
    the import allowlist of the strict blackbox.
    """
    if dict_obs:
        get_state_comment = _BB_GET_STATE_COMMENT_JSON_DICT
        space_metadata = _BB_SPACE_METADATA_JSON_DICT
        obs_conversion = _BB_OBS_JSON_DICT
    elif object_centric:
        get_state_comment = _BB_GET_STATE_COMMENT_OBJECT_CENTRIC
        space_metadata = _BB_SPACE_METADATA_OBJECT_CENTRIC
        obs_conversion = _BB_OBS_CONVERSION_OBJECT_CENTRIC_TEMPLATE.format(
            subjects="Observations" if strict else "Observations and `env.get_state()`"
        )
    else:
        get_state_comment = _BB_GET_STATE_COMMENT_VECTOR
        space_metadata = _BB_SPACE_METADATA_VECTOR
        obs_conversion = _STRICT_BB_OBS_VECTOR if strict else _BB_OBS_CONVERSION_VECTOR
    return _BLACKBOX_INTERACTION_SPEC_TEMPLATE.format(
        strict_note=_STRICT_BB_NOTE if strict else "",
        snapshot_lines=(
            ""
            if strict
            else _BB_SNAPSHOT_LINES.format(get_state_comment=get_state_comment)
        ),
        space_metadata=space_metadata,
        helpers=_STRICT_BB_HELPERS if strict else _BB_PRIMITIVES_HELPER,
        obs_conversion=obs_conversion,
        set_state_note=set_state_note,
        import_rule=_STRICT_BB_IMPORT_RULE if strict else "",
    )


# CDL-only set_state_note value for blackbox_interaction_spec.
BLACKBOX_SET_STATE_NOTE = (
    " Use `set_state` to put the environment "
    "into the state a behavior's precondition requires when testing it in "
    "isolation."
)

# Prefix for an optional env description in blackbox mode.
BLACKBOX_DESCRIPTION_PREFIX = """\

The environment is described below.

"""

# Task-prompt opener; the goal + eval budget live in the system prompt
# (generalization_goal), so the scaffold is just this line.
_SCAFFOLD_INTRO_OPENER = "You are writing {approach_kind} for {target}."

# System-prompt goal: generalize to any instance, or specialize to one named
# instance.
_GENERALIZE_GOAL = (
    "Your program must generalize to any instance of this environment (any "
    "env.reset())."
)
_PER_INSTANCE_GOAL_TEMPLATE = (
    "Your program only needs to solve the single instance produced by "
    "`{reset_call}`; you may specialize entirely to it."
)

# Eval-time wall-clock budget appended to the goal; {timeout} is the shared eval_timeout.
# {advice} is _EVAL_SEARCH_ADVICE by default and empty when a run turns the advice
# off (approach.search_advice_prompt=false); the time limit itself is always stated.
_EVAL_BUDGET_CLAUSE = (
    "At evaluation time your program is given {timeout:g} seconds of wall-clock "
    "per instance; if it exceeds this budget it is stopped and the instance is "
    "scored as a failure{advice}."
)
_EVAL_SEARCH_ADVICE = (
    ", so it must select actions efficiently rather than rely "
    "on exhaustive search or slow planners"
)


def per_instance_directive(seed: int, count: int | None = None) -> str:
    """The per-instance goal sentence, naming the exact reset call.

    For a variable-count env *count* pins the object count, so the agent develops
    against the same ``(seed, count)`` instance it is scored on rather than an
    unpinned reset that would sample a different in-distribution count.
    """
    reset_call = (
        f"env.reset(seed={seed})"
        if count is None
        else f"env.reset(seed={seed}, options={{'object_count': {count}}})"
    )
    return _PER_INSTANCE_GOAL_TEMPLATE.format(reset_call=reset_call)


def generalization_goal(
    timeout: float,
    *,
    per_instance_seed: int | None = None,
    per_instance_count: int | None = None,
    search_advice: bool = True,
) -> str:
    """The goal + eval-budget statement placed at the top of the system prompt.

    Generalized runs (``per_instance_seed=None``) must solve any instance; a
    per-instance baseline names the single target instance instead. Both are then
    told the per-instance wall-clock ``timeout`` enforced at evaluation, followed,
    unless ``search_advice`` is off, by the advice to select actions efficiently
    rather than by exhaustive search or slow planners.
    """
    goal = (
        _GENERALIZE_GOAL
        if per_instance_seed is None
        else per_instance_directive(per_instance_seed, per_instance_count)
    )
    budget = _EVAL_BUDGET_CLAUSE.format(
        timeout=timeout, advice=_EVAL_SEARCH_ADVICE if search_advice else ""
    )
    return f"{goal} {budget}"


_SOURCE_OPENER = (
    "Read the environment source files in this directory to understand the "
    "state type, action space, and dynamics."
)

# Shared interface-spec wrapper. {class_interface} is the approach-specific
# GeneratedApproach contract (code block + rules); {run_commands} the
# approach-specific example test invocations.
INTERFACE_SPEC_TEMPLATE = """\
Write `approach.py` containing a class `GeneratedApproach` with the following \
interface:

{class_interface}

{primitives_description}

Write the best approach you can — ideally one that solves the environment \
optimally. Your `approach.py` should only use packages available in the \
current environment. Write test scripts that use the real environment to \
verify your approach works. Once you have a strong candidate, search for \
instances it does not yet solve, then use those failures to improve it.

IMPORTANT: Use `{python_executable}` to run your test scripts, since that \
interpreter has all required packages installed. For example:
```bash
{run_commands}
```\
"""

# ---------------------------------------------------------------------------
# AgenticApproach (monolithic policy) fragments
# ---------------------------------------------------------------------------

# The GeneratedApproach code block, shared by the legacy and neutral interfaces.
_AGENTIC_CLASS_CODE = """\
```python
class GeneratedApproach:
    def __init__(self, action_space, observation_space, primitives):
        \"\"\"Initialize with the environment's gym spaces.\"\"\"
        ...

    def reset(self, state, info):
        \"\"\"Called at the start of each episode with the initial state.\"\"\"
        ...

    def get_action(self, state):
        \"\"\"Return a valid action for the given state.\"\"\"
        ...
```"""

# Approach-specific GeneratedApproach contract, filled into INTERFACE_SPEC_TEMPLATE.
AGENTIC_CLASS_INTERFACE = _AGENTIC_CLASS_CODE + """

The class can maintain internal state between calls (e.g., a computed plan). \
The `reset` method is called at the start of each episode. The `get_action` \
method is called each step and must return a valid action.\
"""

AGENTIC_RUN_COMMANDS = "{python_executable} test_approach.py"

# Appended to the interface spec for a variable-object-count (generalized) env, where
# `state` is an ObjectCentricState rather than a fixed-length vector. Deliberately
# names the object-centric API and forbids vector/index/count assumptions.
OBJECT_CENTRIC_STATE_NOTE = """

IMPORTANT -- this environment has a VARIABLE number of objects. `state` (in both \
`reset` and `get_action`) is an `ObjectCentricState`, NOT a fixed-length vector. It \
is a set of typed objects whose count changes between episodes. Read it with:
- `state.get_objects(type)` -- objects of a type (types are in `observation_space.types`);
- `state.get_object_names()` / `state.get_object_from_name(name)` -- objects by name;
- `state.get(obj, feature)` -- a named feature of an object.
Your approach should in principle work for any number of objects."""

# Geometric-reasoning prompt, shared by both approaches.
GEOMETRY_PROMPT = """\

BEFORE writing any code, briefly describe (in 5-10 bullet points) the key \
geometric relationships in this environment:
- What shapes are involved and how they interact spatially.
- What motions/transformations are needed (translate, rotate, extend arm).
- What collision constraints exist (clearances, boundaries).

Keep this analysis SHORT and QUALITATIVE — no numbers, no arithmetic. \
If you need to compute specific positions or offsets, write a Python \
script to do it and print the results. NEVER do arithmetic in text.
"""

MODULAR_CODE_PROMPT = """\

IMPORTANT: Write MODULAR code, like a skilled software engineer:
- Break your solution into small, self-contained modules in separate .py files.
- Each module should be minimal and focused on a single responsibility, small enough to \
reason about, test, and reuse independently.
- Write and run a test script for each module BEFORE composing them together. Verify each \
piece works in isolation. The tests should play out the modules in the actual environment \
if possible, verifying the conditions before and after execution and ensuring these match \
the expectations, under multiple conditions and edge cases, and should not just rely \
on mock objects or simplified assumptions.
- Your final `approach.py` should import from these modules and compose them into the \
complete solution. Keep `approach.py` itself as thin as possible, it should primarily \
orchestrate your tested modules.
- Prefer many small files over one large file. If a function could be useful in multiple \
contexts, it belongs in its own module.
IMPORTANT: be careful about repeated behavior! If an action or strategy in your \
approach fails, you should design your code to avoid repeating that failure.
"""

# Per-instance budget-stewardship note, appended (after modular-code guidance) only
# when a per-instance seed is set. Leading single newline mirrors MODULAR_CODE_PROMPT
# so the spacing stays at one blank line.
BUDGET_STEWARDSHIP = """\

BUDGET: You are solving seed {seed}, one of many seeds in a larger evaluation. Your \
LLM budget is GLOBAL and shared across all remaining seeds, so anything you spend \
here is taken from future seeds. As soon as you have a working solution for seed \
{seed}, make sure `approach.py` is committed/saved, then stop voluntarily instead of \
polishing further. Do not spend budget exploring unrelated instances.
"""

_AGENTIC_WITH_DESCRIPTION = """\
{scaffold_intro}

{env_description}
{geometry_prompt}
{interface_spec}
{modular_code_prompt}{budget_stewardship}\
"""

_AGENTIC_WITH_SOURCE = """\
{source_opener}
{geometry_prompt}
{interface_spec}
{modular_code_prompt}{budget_stewardship}\
"""

_AGENTIC_BLACKBOX = """\
{scaffold_intro}
{env_description_section}
{blackbox_interaction_spec}
{geometry_prompt}
{interface_spec}
{modular_code_prompt}{budget_stewardship}\
"""

# ---------------------------------------------------------------------------
# AgenticCDLApproach (behavior-decomposed policy) fragments
# ---------------------------------------------------------------------------

# DEPRECATED: CDL prompts kept for reference, unused in experiments, not cleaned.
CDL_DECOMPOSITION_PROMPT = """\

BEFORE writing any low-level code, you MUST first reason about the HIGH-LEVEL \
BEHAVIOR DECOMPOSITION of this task. Think of the task as a fixed sequence of \
phases/behaviors that, when executed in order, solve the environment.

For each behavior, explicitly define:
1. **Name**: A descriptive name.
2. **Precondition** (``initializable(state) -> bool``): Under what state conditions can \
this behavior start? This is a boolean predicate on the observation. This should always \
be true after the previous behavior's subgoal is achieved. For the initial behavior, \
it should be satisfied by the initial state of the environment (env.reset()). \
3. **Subgoal** (``terminated(state) -> bool``): What condition must be true for this \
behavior to be considered complete? Another boolean predicate.
4. **Policy body**: A high-level description of the strategy (e.g., "move above the \
object, lower the arm, activate vacuum, retract arm").
5. **Why this ordering**: Explain why the previous behavior's subgoal satisfies this \
behavior's precondition.

The approach should determine which behavior to start from by checking preconditions \
BACKWARDS from the last behavior. If the last behavior's precondition is already \
satisfied, skip all earlier behaviors.

Write out your full decomposition BEFORE writing any code. This decomposition is the \
most important part of your solution.
"""

CDL_BEHAVIOR_IMPLEMENTATION_PROMPT = """\

IMPORTANT: You MUST follow this EXACT file structure. Do NOT put everything in \
one file. Do NOT put helper functions inside approach.py or behavior files.

Required files:
{obs_helpers_desc}{obs_inspection_note}\
{obs_helpers_note}
- ``act_helpers.py`` — ALL functions that help generate actions. This includes \
waypoint interpolation, action clipping, proportional controllers, etc. \
Every "magic number" related to action generation (step limits, arm extension \
rate, etc.) MUST be a named constant here. \
{act_helpers_note}
- ``behaviors.py`` — ALL behavior classes. Each behavior inherits from the \
``Behavior`` base class (provided in ``behavior.py``). Behaviors import from \
``obs_helpers`` and ``act_helpers`` but contain NO magic numbers themselves.
- ``approach.py`` — ONLY the ``GeneratedApproach`` class. It imports behaviors \
from ``behaviors.py`` and does NOTHING except: (1) in ``reset``, determine \
the behavior sequence by checking ``initializable`` backwards, (2) in \
``get_action``, delegate to the current behavior's ``step()`` and advance \
when ``terminated()`` returns True. NO control logic, NO observation parsing, \
NO action generation in this file.

CRITICAL RULES:
- NO magic numbers anywhere except as named constants in obs_helpers.py or \
act_helpers.py. Every numeric literal (tolerances, offsets, indices, limits) \
must have a descriptive name. ``0.05`` is WRONG; ``DX_LIMIT = 0.05`` is RIGHT.
{obs_access_rule}
- approach.py must be THIN. Its reset() only builds a behavior deque using \
backward precondition checking. Its get_action() only delegates to the \
current behavior and advances on termination. Nothing else.

A ``Behavior`` base class is provided in your working directory as ``behavior.py``:

```python
from behavior import Behavior

class MyBehavior(Behavior):
    def reset(self, x):
        \"\"\"Initialize internal state for a new execution.\"\"\"
        ...
    def initializable(self, x) -> bool:
        \"\"\"Return True if the precondition is met.\"\"\"
        ...
    def terminated(self, x) -> bool:
        \"\"\"Return True if the subgoal has been achieved.\"\"\"
        ...
    def step(self, x):
        \"\"\"Return the next action.\"\"\"
        ...
```

Testing protocol — for EACH behavior, write and run a test script that:
1. Resets the environment (try multiple seeds: 0, 1, 2, 3, 42).
2. If needed, manually sets up the state so the behavior's precondition is met \
(e.g., move obstructions away for a "pick" behavior).
3. Calls ``behavior.reset(state)``, then loops ``behavior.step(state)`` until \
``behavior.terminated(state)`` returns True.
4. **Asserts** that the subgoal is actually achieved and the behavior completes \
within a reasonable number of steps.
5. Only after ALL behaviors pass their individual tests, compose them into the \
final ``approach.py``.

IMPORTANT: If a behavior's action plan is exhausted but the subgoal is not \
reached, re-generate the plan from the current observation instead of \
repeating the same failed plan.
"""

CDL_OBS_INSPECTION_NOTE = """\
BEFORE writing this file, you MUST run: \
``feats = env.unwrapped.observation_space.devectorize(obs)`` \
to inspect the observation structure. This returns a dictionary mapping \
feature names to their values, so you can see exactly what each part of \
the observation vector represents. Use this to determine the correct \
indices, feature names, and semantics — do NOT guess the observation layout. \
"""

CDL_OBS_INSPECTION_NOTE_BLACKBOX = """\
BEFORE writing this file, you MUST map the observation layout empirically \
with env_client: reset with several seeds, perturb the state with \
``set_state``, and observe which observation entries change as you act. \
Do NOT guess the observation layout. \
"""

CDL_OBS_INSPECTION_NOTE_OBJECT_CENTRIC = (
    "BEFORE writing this file, you MUST inspect the state: iterate "
    "``state.get_objects(type)`` / ``state.get_object_names()`` and print each "
    "object's features with ``state.get(obj, feature)`` to see the types and "
    "features present. Do NOT guess the layout, and do NOT assume a fixed number "
    "of objects. "
)

# obs_helpers.py description + the behavior obs-access rule, selected by whether the
# observation is a flat vector or a variable-count ObjectCentricState.
CDL_OBS_HELPERS_DESC_VECTOR = (
    "- ``obs_helpers.py`` — ALL functions that parse/interpret the observation "
    "vector. This includes extracting object positions, computing geometric "
    "predicates, and any named constants for observation indices. Every "
    '"magic number" related to observation parsing MUST be a named constant here. '
)
CDL_OBS_HELPERS_DESC_OBJECT_CENTRIC = (
    "- ``obs_helpers.py`` — ALL functions that read the ``ObjectCentricState``. "
    "This includes extracting object poses/features, computing geometric "
    "predicates, and any named constants for feature names or thresholds (the "
    'state has NO fixed indices). Every "magic number" related to reading the '
    "state MUST be a named constant here. "
)
CDL_OBS_ACCESS_RULE_VECTOR = (
    "- Behaviors must use obs_helpers for ALL observation access. Never index "
    "into the observation array directly inside a behavior — use named "
    "extraction functions like ``extract_robot(obs)``, "
    '``extract_rect(obs, "target_block")``.'
)
CDL_OBS_ACCESS_RULE_OBJECT_CENTRIC = (
    "- Behaviors must use obs_helpers for ALL state access. Never touch the raw "
    "``ObjectCentricState`` inside a behavior — use named functions like "
    '``robot_pose(state)`` or ``objects_of_type(state, "obstruction")`` that read '
    "the typed objects (``state.get_objects`` / ``state.get_object_from_name`` / "
    "``state.get``) and never assume a fixed object count."
)

CDL_CLASS_INTERFACE = """\
```python
from collections import deque
from behaviors import BehaviorA, BehaviorB  # your behavior classes

class GeneratedApproach:
    def __init__(self, action_space, observation_space, primitives):
        self._behaviors = deque()
        self._current = None

    def reset(self, state, info):
        # Determine behavior sequence by checking preconditions BACKWARDS.
        # This is the ONLY logic allowed here.
        b_last = BehaviorB()
        b_first = BehaviorA()
        if b_last.initializable(state):
            self._behaviors = deque([b_last])
        else:
            self._behaviors = deque([b_first, b_last])
        self._current = self._behaviors.popleft()
        self._current.reset(state)

    def get_action(self, state):
        # Advance to next behavior when subgoal reached.
        if self._current.terminated(state) and self._behaviors:
            self._current = self._behaviors.popleft()
            self._current.reset(state)
        return self._current.step(state)
```

The ``reset`` method MUST ONLY build a behavior deque using backward \
precondition checking. The ``get_action`` method MUST ONLY delegate to the \
current behavior and advance on termination. No other logic is allowed in \
approach.py — all intelligence lives in the behaviors and helpers.\
"""

CDL_RUN_COMMANDS = (
    "{python_executable} test_behavior_[behavior_name].py\n"
    "{python_executable} test_approach.py"
)

CDL_INITIAL_HELPERS_PROMPT = """\

IMPORTANT: You have been provided with initial versions of ``obs_helpers.py`` \
and ``act_helpers.py`` in your working directory. These files contain CORRECT \
observation parsing (feature indices, object layout, extraction functions) and \
action generation helpers (waypoint interpolation, action limits) for this \
environment. You MUST use them as your starting point:

- **DO NOT** rewrite observation parsing from scratch — the provided \
``obs_helpers.py`` already has the correct feature layout and extraction \
functions.
- **DO NOT** rewrite action helpers from scratch — the provided \
``act_helpers.py`` already has correct action limits and waypoint utilities.
- You MAY and SHOULD add new helper functions, constants, or geometric \
predicates to these files as needed for your behaviors.
- You MAY modify existing functions if you need to extend them, but do not \
change the core observation layout or action format — they are correct.

Start by reading these files to understand the observation structure and \
available utilities before writing any behaviors.
"""

# Filled into the behavior-impl prompt's {obs_helpers_note}/{act_helpers_note}
# slots when env-specific helper files are provided.
CDL_HELPERS_PROVIDED_NOTE = (
    "This file is ALREADY PROVIDED in your working directory with "
    "correct parsing logic. Read it first, then extend it with any "
    "additional helpers you need. Do NOT rewrite it from scratch."
)

_CDL_WITH_DESCRIPTION = (
    "{scaffold_intro}\n\n"
    "{env_description}\n"
    "{initial_helpers_prompt}{geometry_prompt}{cdl_decomposition_prompt}\n"
    "{interface_spec}\n"
    "{behavior_implementation_prompt}"
)

# The optional initial-helpers and geometry fragments each begin with their own
# newline, so they are concatenated directly rather than each occupying its own
# template line; that keeps a single blank line between sections instead of
# accumulating blank lines when a fragment is empty.
_CDL_WITH_SOURCE = (
    "{source_opener}\n"
    "{initial_helpers_prompt}{geometry_prompt}{cdl_decomposition_prompt}\n"
    "{interface_spec}\n"
    "{behavior_implementation_prompt}"
)

_CDL_BLACKBOX = (
    "{scaffold_intro}\n"
    "{env_description_section}\n"
    "{blackbox_interaction_spec}\n"
    "{initial_helpers_prompt}{geometry_prompt}{cdl_decomposition_prompt}\n"
    "{interface_spec}\n"
    "{behavior_implementation_prompt}"
)

# ---------------------------------------------------------------------------
# LLMGenPlanApproach (non-agentic baseline) fragments
# ---------------------------------------------------------------------------
# Kept faithful to the upstream llm-genplan method; textually independent from
# the agentic prompts above (single code block, no test scripts).

_GENPLAN_INTERFACE_SPEC_TEMPLATE = """\
Implement the strategy as a Python class named `GeneratedApproach` in a single \
code block:

```python
class GeneratedApproach:
    def __init__(self, action_space, observation_space, primitives):
        \"\"\"action_space and observation_space are the gym spaces above.\"\"\"
        ...

    def reset(self, state, info):
        \"\"\"Called at the start of each episode with the initial observation.\"\"\"
        ...

    def get_action(self, state):
        \"\"\"Return a valid action (matching action_space) for this state.\"\"\"
        ...
```

{state_description} `get_action` is \
called every step and must return an action inside the action space. The class \
may keep internal state between calls (e.g. a precomputed plan).

{submission_contract}"""

GENPLAN_SUBMISSION_CONTRACT = """\
Your response is an automated code submission: it will be extracted and compiled \
as Python source, not read as prose. Return exactly one Python code block containing \
the complete module, including all imports, helpers, and `GeneratedApproach`. If you \
want to include commentary, put it inside the code block as Python comments. Do not \
write prose outside the code block or return a partial edit."""

# A fixed-count env hands the policy a flat vector; a variable-count (generalized)
# env hands it an ObjectCentricState, spelled out by OBJECT_CENTRIC_STATE_NOTE.
_GENPLAN_VECTOR_STATE = "`state` is a numpy observation matching the observation space."
_GENPLAN_OBJECT_CENTRIC_STATE = (
    "`state` is an `ObjectCentricState` (detailed in the note below), not a numpy "
    "vector."
)

GENPLAN_INTERFACE_SPEC = _GENPLAN_INTERFACE_SPEC_TEMPLATE.format(
    state_description=_GENPLAN_VECTOR_STATE,
    submission_contract=GENPLAN_SUBMISSION_CONTRACT,
)


def genplan_interface_spec(object_centric: bool = False) -> str:
    """The GenPlan ``GeneratedApproach`` interface spec.

    A variable-count env's observation is an ``ObjectCentricState``, so describe it as
    such and append the object-centric usage note rather than calling it a vector.
    """
    if not object_centric:
        return GENPLAN_INTERFACE_SPEC
    return (
        _GENPLAN_INTERFACE_SPEC_TEMPLATE.format(
            state_description=_GENPLAN_OBJECT_CENTRIC_STATE,
            submission_contract=GENPLAN_SUBMISSION_CONTRACT,
        )
        + OBJECT_CENTRIC_STATE_NOTE
    )


GENPLAN_SUMMARY_PROMPT = "Write a short summary of this environment in words."

GENPLAN_STRATEGY_PROMPT = (
    "There is a simple strategy for solving all instances of this environment. "
    "What is that strategy?"
)


# ---------------------------------------------------------------------------
# Composition helpers (pure: strings/bools in, string out)
# ---------------------------------------------------------------------------


def build_system_prompt(
    *,
    intro: str,
    blackbox: bool,
    backend_name: str,
    timeout: float,
    token_budget: bool = False,
    mcp_tools: tuple[str, ...] = (),
    object_centric: bool = False,
    blackbox_strict: bool = False,
    per_instance_seed: int | None = None,
    per_instance_count: int | None = None,
    dict_obs: bool = False,
    search_advice: bool = True,
) -> str:
    """Compose a coding-agent system prompt from shared fragments.

    After ``intro`` comes the goal + eval budget (``generalization_goal``):
    generalize, or specialize to the ``per_instance_seed`` instance, under the
    ``timeout``. Then the shared file-discipline and subagent fragments, the
    optional token-budget fragment (only when ``token_budget``), the backend
    suffix, and the optional MCP-tools fragments. ``object_centric`` drops the
    flat-vector render mode; ``dict_obs`` replaces it with rendering observations
    from test scripts. ``search_advice=False`` keeps the time limit but drops the
    advice against exhaustive search and slow planners.
    """
    goal = generalization_goal(
        timeout,
        per_instance_seed=per_instance_seed,
        per_instance_count=per_instance_count,
        search_advice=search_advice,
    )
    subagents = SYSTEM_SUBAGENTS_BLACKBOX if blackbox else SYSTEM_SUBAGENTS
    system_prompt = (
        intro
        + goal
        + " "
        + SYSTEM_FILE_DISCIPLINE
        + subagents
        + (SYSTEM_TOKEN_BUDGET if token_budget else "")
    )
    if backend_name == "opencode":
        system_prompt += OPENCODE_PROMPT_SUFFIX
    elif backend_name == "claude":
        system_prompt += CLAUDE_PROMPT_SUFFIX
    if mcp_tools:
        if dict_obs:
            system_prompt += MCP_TOOLS_SYSTEM_PROMPT_SUFFIX_JSON_DICT
        elif object_centric:
            system_prompt += MCP_TOOLS_SYSTEM_PROMPT_SUFFIX_OBJECT_CENTRIC
        elif blackbox_strict:
            system_prompt += MCP_TOOLS_SYSTEM_PROMPT_SUFFIX_STRICT_BLACKBOX
        elif blackbox:
            system_prompt += MCP_TOOLS_SYSTEM_PROMPT_SUFFIX_BLACKBOX
        else:
            system_prompt += MCP_TOOLS_SYSTEM_PROMPT_SUFFIX
    return system_prompt


def build_interface_spec(
    *,
    class_interface: str,
    run_commands: str,
    python_executable: str,
    primitives_description: str,
    blackbox: bool,
    object_centric: bool = False,
) -> str:
    """Fill the shared interface-spec template with an approach's class contract and run
    commands; append the inspect-source suffix when the agent can read env source (non-
    blackbox), and the object-centric-state note for a variable-count env."""
    interface_spec = INTERFACE_SPEC_TEMPLATE.format(
        class_interface=class_interface,
        primitives_description=primitives_description,
        python_executable=python_executable,
        run_commands=run_commands.format(python_executable=python_executable),
    )
    if object_centric:
        interface_spec += OBJECT_CENTRIC_STATE_NOTE
    if not blackbox:
        interface_spec += INSPECT_SOURCE_SUFFIX.format(
            python_executable=python_executable
        )
    return interface_spec


def build_mcp_tool_lines(
    *,
    mcp_tools: tuple[str, ...],
    backend_name: str,
    blackbox: bool,
    object_centric: bool = False,
    blackbox_strict: bool = False,
    dict_obs: bool = False,
) -> str:
    """Return the MCP-tools section appended to the primitives description, or "" when
    no MCP tools are configured."""
    if not mcp_tools:
        return ""
    tool_descs = mcp_tool_descriptions(
        backend_name,
        blackbox=blackbox,
        object_centric=object_centric,
        strict_blackbox=blackbox_strict,
        dict_obs=dict_obs,
    )
    lines = [
        "\n\nYou also have MCP tools for visual debugging (they do NOT "
        "affect your test scripts):\n",
    ]
    for name in mcp_tools:
        if name in tool_descs:
            lines.append(f"- {tool_descs[name]}")
    return "\n".join(lines)


def _env_description_section(blackbox_description: str | None) -> str:
    if blackbox_description is None:
        return ""
    return BLACKBOX_DESCRIPTION_PREFIX + blackbox_description + "\n"


def _scaffold_intro(approach_kind: str, blackbox: bool) -> str:
    """The task-prompt opener line; the goal now lives in the system prompt."""
    target = (
        "an environment that you can only access as a black box"
        if blackbox
        else "the environment described below"
    )
    return _SCAFFOLD_INTRO_OPENER.format(approach_kind=approach_kind, target=target)


def build_agentic_prompt(
    *,
    blackbox: bool,
    interface_spec: str,
    geometry: bool,
    modular_code: bool,
    env_description: str | None,
    per_instance_seed: int | None = None,
    object_centric: bool = False,
    blackbox_strict: bool = False,
    dict_obs: bool = False,
) -> str:
    """Compose the monolithic-approach task prompt.

    The goal + eval budget are in the system prompt, not here; a
    ``per_instance_seed`` only adds the budget-stewardship note. ``object_centric``
    selects the object-centric black-box interaction spec, and ``dict_obs`` the
    plain-dict one. With ``per_instance_seed=None`` and ``object_centric=False`` the
    output is unchanged.
    """
    geometry_prompt = GEOMETRY_PROMPT if geometry else ""
    modular = MODULAR_CODE_PROMPT if modular_code else ""
    budget_stewardship = (
        BUDGET_STEWARDSHIP.format(seed=per_instance_seed)
        if per_instance_seed is not None
        else ""
    )
    if blackbox:
        return _AGENTIC_BLACKBOX.format(
            scaffold_intro=_scaffold_intro("an approach", blackbox=True),
            env_description_section=_env_description_section(env_description),
            blackbox_interaction_spec=blackbox_interaction_spec(
                object_centric=object_centric,
                set_state_note="",
                strict=blackbox_strict,
                dict_obs=dict_obs,
            ),
            geometry_prompt=geometry_prompt,
            interface_spec=interface_spec,
            modular_code_prompt=modular,
            budget_stewardship=budget_stewardship,
        )
    if env_description is not None:
        return _AGENTIC_WITH_DESCRIPTION.format(
            scaffold_intro=_scaffold_intro("an approach", blackbox=False),
            env_description=env_description,
            geometry_prompt=geometry_prompt,
            modular_code_prompt=modular,
            interface_spec=interface_spec,
            budget_stewardship=budget_stewardship,
        )
    return _AGENTIC_WITH_SOURCE.format(
        source_opener=_SOURCE_OPENER,
        geometry_prompt=geometry_prompt,
        modular_code_prompt=modular,
        interface_spec=interface_spec,
        budget_stewardship=budget_stewardship,
    )


def build_cdl_prompt(
    *,
    blackbox: bool,
    interface_spec: str,
    geometry: bool,
    env_description: str | None,
    has_initial_helpers: bool,
    object_centric: bool = False,
) -> str:
    """Compose the behavior-decomposed-approach task prompt.

    For a variable-count env the observation is an ObjectCentricState, so the obs-
    parsing guidance (inspection note, obs_helpers description, obs-access rule) reads
    typed objects instead of indexing a vector.
    """
    geometry_prompt = GEOMETRY_PROMPT if geometry else ""
    initial_helpers = CDL_INITIAL_HELPERS_PROMPT if has_initial_helpers else ""
    helpers_note = CDL_HELPERS_PROVIDED_NOTE if has_initial_helpers else ""
    if object_centric:
        obs_inspection_note = CDL_OBS_INSPECTION_NOTE_OBJECT_CENTRIC
        obs_helpers_desc = CDL_OBS_HELPERS_DESC_OBJECT_CENTRIC
        obs_access_rule = CDL_OBS_ACCESS_RULE_OBJECT_CENTRIC
    else:
        obs_inspection_note = (
            CDL_OBS_INSPECTION_NOTE_BLACKBOX if blackbox else CDL_OBS_INSPECTION_NOTE
        )
        obs_helpers_desc = CDL_OBS_HELPERS_DESC_VECTOR
        obs_access_rule = CDL_OBS_ACCESS_RULE_VECTOR
    behavior_impl_prompt = CDL_BEHAVIOR_IMPLEMENTATION_PROMPT.format(
        obs_helpers_desc=obs_helpers_desc,
        obs_inspection_note=obs_inspection_note,
        obs_helpers_note=helpers_note,
        act_helpers_note=helpers_note,
        obs_access_rule=obs_access_rule,
    )
    if blackbox:
        return _CDL_BLACKBOX.format(
            scaffold_intro=_scaffold_intro("a behavior-based approach", blackbox=True),
            env_description_section=_env_description_section(env_description),
            blackbox_interaction_spec=blackbox_interaction_spec(
                object_centric=object_centric, set_state_note=BLACKBOX_SET_STATE_NOTE
            ),
            initial_helpers_prompt=initial_helpers,
            geometry_prompt=geometry_prompt,
            cdl_decomposition_prompt=CDL_DECOMPOSITION_PROMPT,
            interface_spec=interface_spec,
            behavior_implementation_prompt=behavior_impl_prompt,
        )
    if env_description is not None:
        return _CDL_WITH_DESCRIPTION.format(
            scaffold_intro=_scaffold_intro("a behavior-based approach", blackbox=False),
            env_description=env_description,
            geometry_prompt=geometry_prompt,
            cdl_decomposition_prompt=CDL_DECOMPOSITION_PROMPT,
            interface_spec=interface_spec,
            behavior_implementation_prompt=behavior_impl_prompt,
            initial_helpers_prompt=initial_helpers,
        )
    return _CDL_WITH_SOURCE.format(
        source_opener=_SOURCE_OPENER,
        initial_helpers_prompt=initial_helpers,
        geometry_prompt=geometry_prompt,
        cdl_decomposition_prompt=CDL_DECOMPOSITION_PROMPT,
        interface_spec=interface_spec,
        behavior_implementation_prompt=behavior_impl_prompt,
    )


# ---------------------------------------------------------------------------
# Neutral prompt (strict blackbox, generalized runs only)
# ---------------------------------------------------------------------------
# A "vanilla" alternative to the prompts above, for studying what agents decide on
# their own. It states the task, how an instance is scored, the interface, and the
# sandbox as facts, and gives no advice on how to solve the task, how to work, how
# long the program may run, how much to spend, or when to stop. The legacy prompts
# above stay byte-identical so old-vs-neutral runs can be compared.

NEUTRAL_GOAL = (
    "You are writing a policy for a gymnasium environment, as a Python class in "
    "`approach.py`. `approach.py` should be a general solution that works across "
    "different instances of this environment, not only the instances you try. It "
    "will be evaluated on new instances that you have not seen, which may differ "
    "from the ones you see during development. An instance is solved when its "
    "episode ends with `terminated=True` within the episode's step limit. Whatever "
    "`approach.py` contains when the run ends is what gets evaluated."
)

# Single-sentence additions to the neutral prompt (Pareto-front study). Each run turns
# on any subset; they are appended to the goal paragraph in this order, so a combined
# version is exactly the sum of its single-addition versions. The time-limit sentence
# is the legacy eval-budget clause without its efficiency advice, with "this budget"
# changed to "this limit" so that "budget" is free for the model budget.
NEUTRAL_TIME_LIMIT_TEMPLATE = (
    "At evaluation time your program is given {seconds:g} seconds of wall-clock per "
    "instance; if it exceeds this limit it is stopped and the instance is scored as "
    "a failure."
)
NEUTRAL_SPEED_SENTENCE = (
    "Your program should use little computation time to select each action."
)


def neutral_goal(*, time_limit_s: float | None = None, speed: bool = False) -> str:
    """The neutral goal paragraph plus the additions a run turns on.

    *time_limit_s* states that many seconds of wall-clock per instance (the number
    told, which may be below the enforced ``eval_timeout``); *speed* adds the request
    to use little computation time per action. With neither, it is ``NEUTRAL_GOAL``.
    """
    parts = [NEUTRAL_GOAL]
    if time_limit_s is not None:
        parts.append(NEUTRAL_TIME_LIMIT_TEMPLATE.format(seconds=time_limit_s))
    if speed:
        parts.append(NEUTRAL_SPEED_SENTENCE)
    return " ".join(parts)


_NEUTRAL_FILES = (
    "Write all files to the current working directory using relative paths only. "
)

# Backend facts only (tool naming); the legacy suffixes' subagent advice is dropped.
# The Codex CLI needs no note.
_NEUTRAL_BACKEND_FACTS = {
    "claude": (
        "Tool names are case-sensitive: Bash, Read, Write, Edit, Glob, Grep, Task."
    ),
    "opencode": (
        "Your tools use lowercase names: bash, read, write, edit, glob, grep, task."
    ),
}

_NEUTRAL_OPENER = (
    "You are writing an approach for an environment that you can only access as a "
    "black box."
)

# The legacy strict note minus its leading space; the import rule minus its leading
# blank line. Both are kept verbatim: they are the experiment's isolation controls.
_NEUTRAL_NO_SOURCE = (
    "The environment's source code is not available anywhere on this machine."
)
_NEUTRAL_LIVE_SERVER = (
    " A live environment server is running. Interact with it through "
    "`env_client.py` in your working directory:"
)
_NEUTRAL_SOURCE_NOTE = _NEUTRAL_NO_SOURCE + _STRICT_BB_NOTE + _NEUTRAL_LIVE_SERVER
# Prompt version N_I: in place of the no-libraries sentence, which simulators there are.
_NEUTRAL_SIMULATORS_NOTE = (
    " The physics simulators "
    + ", ".join(f"`{name}`" for name in list(STRICT_SIMULATORS)[:-1])
    + f", and `{list(STRICT_SIMULATORS)[-1]}` are installed."
)
_NEUTRAL_SOURCE_NOTE_SIMULATORS = (
    _NEUTRAL_NO_SOURCE + _NEUTRAL_SIMULATORS_NOTE + _NEUTRAL_LIVE_SERVER
)

_NEUTRAL_CLIENT_BLOCK = """\
```python
from env_client import make_env

env = make_env()  # fresh environment instance per call
obs, info = env.reset(seed=0)
obs, reward, terminated, truncated, info = env.step(action)
env.close()
```"""

_NEUTRAL_OBS_OBJECT_CENTRIC = (
    "Observations are `ObjectCentricState` objects, not fixed-length arrays; the "
    "number of objects varies between episodes. Read a state with "
    "`get_objects(type)`, `get_object_names()`, `get_object_from_name(name)`, and "
    "`get(obj, feature)`; iterate objects via `get_objects(...)`, not `for obj in "
    "ocs`. The evaluation harness passes the same object-centric "
    "`observation_space` to `GeneratedApproach`, and the `state` it receives is the "
    "same `ObjectCentricState`."
)

_NEUTRAL_INDEPENDENT_ENVS = (
    "Every `make_env()` call creates an independent environment instance."
)

_NEUTRAL_NO_ENV_CLIENT = (
    "`approach.py` must not import `env_client`: it is evaluated against the real "
    "environment by a separate harness that calls `reset(state, info)` and "
    "`get_action(state)` directly."
)

_NEUTRAL_INTERFACE_LEAD = (
    "Write `approach.py` containing a class `GeneratedApproach` with the following "
    "interface:"
)

_NEUTRAL_LIFECYCLE = (
    "`reset` is called at the start of each episode with the initial state and the "
    "`info` from the environment's reset; `get_action` is called at each step and "
    "must return a valid action."
)

# MCP tools as facts: each tool's signature and what it returns, plus the one
# technical constraint. No workflow or delegation advice. render_policy's optional
# max_steps (a render length, default 1000) is left out so the prompt names no step
# number; the tool's own schema still lists it.
_NEUTRAL_MCP_LEAD = "You also have MCP tools that render images:"
_NEUTRAL_MCP_TOOLS_OBJECT_CENTRIC = {
    "render_state": (
        '`{name}(seed=42, object_count=None, label="")`: renders the state after '
        "`env.reset(seed=seed)` as a PNG and returns its path."
    ),
    "render_policy": (
        '`{name}(approach_dir=".", seed=42, max_frames=100, object_count=None)`: '
        "runs one episode of `approach_dir/approach.py` from "
        "`env.reset(seed=seed)` and saves its frames as PNGs; returns their paths."
    ),
}
_NEUTRAL_MCP_TOOLS_VECTOR = {
    "render_state": (
        '`{name}(seed=42, state=None, label="")`: renders the state after '
        "`env.reset(seed=seed)`, or the observation given as `state` (a flat list "
        "of floats such as `obs.tolist()`), as a PNG and returns its path."
    ),
    "render_policy": (
        '`{name}(approach_dir=".", seed=42, max_frames=100)`: runs '
        "one episode of `approach_dir/approach.py` from `env.reset(seed=seed)` and "
        "saves its frames as PNGs; returns their paths."
    ),
}
_NEUTRAL_MCP_SUBAGENTS = (
    "MCP tools can be called only by you directly, not from inside subagents."
)


# Sections of an environment description card that give advice rather than facts.
# A variable-count card's "Generalization" section tells the agent to handle any
# object count; the neutral prompt does not mention object counts.
_NEUTRAL_DROPPED_DESCRIPTION_SECTIONS = ("Generalization",)


def _drop_markdown_sections(text: str, headings: tuple[str, ...]) -> str:
    """Remove each ``## <heading>`` section (up to the next ``## `` heading)."""
    kept: list[str] = []
    skipping = False
    for line in text.splitlines(keepends=True):
        if line.startswith("## "):
            skipping = line[3:].strip() in headings
        if not skipping:
            kept.append(line)
    return "".join(kept)


def build_neutral_system_prompt(
    *, backend_name: str, time_limit_s: float | None = None, speed: bool = False
) -> str:
    """The neutral system prompt: goal and scoring facts, files, version control.

    By default it names no wall-clock or model budget and no stopping rule;
    *time_limit_s* and *speed* append the study's single-sentence additions to the
    goal paragraph (see :func:`neutral_goal`).
    """
    goal = neutral_goal(time_limit_s=time_limit_s, speed=speed)
    parts = [goal, (_NEUTRAL_FILES + _VERSION_CONTROL).rstrip()]
    if backend_name in _NEUTRAL_BACKEND_FACTS:
        parts.append(_NEUTRAL_BACKEND_FACTS[backend_name])
    return "\n\n".join(parts)


def _neutral_mcp_tool_lines(
    mcp_tools: tuple[str, ...], backend_name: str, vector_obs: bool
) -> str:
    """The neutral MCP paragraph, or "" when no MCP tools are configured.

    Flat-vector observations get the signatures with a ``state`` argument; object-
    centric and dict observations get the ones with ``object_count`` instead.
    """
    if not mcp_tools:
        return ""
    namer = (
        mcp_tool_name_opencode if backend_name == "opencode" else mcp_tool_name_claude
    )
    templates = (
        _NEUTRAL_MCP_TOOLS_VECTOR if vector_obs else _NEUTRAL_MCP_TOOLS_OBJECT_CENTRIC
    )
    lines = [_NEUTRAL_MCP_LEAD]
    for tool in mcp_tools:
        if tool in templates:
            lines.append("- " + templates[tool].format(name=namer(tool)))
    lines.append(_NEUTRAL_MCP_SUBAGENTS)
    return "\n".join(lines)


def build_neutral_task_prompt(
    *,
    python_executable: str,
    object_centric: bool,
    env_description: str | None = None,
    mcp_tools: tuple[str, ...] = (),
    backend_name: str = "claude",
    dict_obs: bool = False,
    simulators: bool = False,
) -> str:
    """The neutral strict-blackbox task prompt.

    Keeps the strict sandbox facts (no source, no simulator libraries, the import
    allowlist, the reset/step-only surface) and the interface; drops every instruction
    about solution quality, testing, efficiency, or the object count. ``dict_obs`` (a
    ``JSONDictSpace``, e.g. Virtual Tools) describes plain-dict observations and takes
    precedence over ``object_centric``. ``simulators`` (prompt version N_I)
    replaces the no-libraries sentence with one naming the installed simulators and
    adds them to the allowlist; nothing suggests using them.
    """
    if dict_obs:
        spaces, observations = _SPACES_JSON_DICT, _NEUTRAL_OBS_JSON_DICT
    elif object_centric:
        spaces, observations = _SPACES_OBJECT_CENTRIC, _NEUTRAL_OBS_OBJECT_CENTRIC
    else:
        spaces, observations = _SPACES_VECTOR, _STRICT_BB_OBS_VECTOR
    parts = [_NEUTRAL_OPENER]
    if env_description is not None:
        description = _drop_markdown_sections(
            env_description, _NEUTRAL_DROPPED_DESCRIPTION_SECTIONS
        )
        parts += ["The environment is described below.", description.strip()]
    parts += [
        _NEUTRAL_SOURCE_NOTE_SIMULATORS if simulators else _NEUTRAL_SOURCE_NOTE,
        _NEUTRAL_CLIENT_BLOCK,
        spaces,
        _STRICT_BB_HELPERS,
        observations,
        _NEUTRAL_INDEPENDENT_ENVS,
        _strict_bb_import_rule(simulators).strip(),
        _NEUTRAL_NO_ENV_CLIENT,
        _NEUTRAL_INTERFACE_LEAD,
        _AGENTIC_CLASS_CODE,
        _NEUTRAL_LIFECYCLE,
    ]
    mcp_lines = _neutral_mcp_tool_lines(
        mcp_tools, backend_name, vector_obs=not (object_centric or dict_obs)
    )
    if mcp_lines:
        parts.append(mcp_lines)
    parts.append(f"Run Python with `{python_executable}`.")
    return "\n\n".join(parts) + "\n"
