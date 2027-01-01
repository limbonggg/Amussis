"""Locked state write-door orchestration and mutator-result adoption."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TypeVar, cast

from amussis.engine.contracts.state_types import StateModel
from amussis.engine.plan_state import PlanModel

_STATE_DOCUMENT_KEYS = ("work_items", "issues")

T = TypeVar("T")


def _adopt_mutator_result(state: StateModel, result: object) -> StateModel:
    """Decide which document a ``mutate_state`` call has to persist.

    Two contracts are supported, and both are deliberate:

    * **mutate in place** — ``fn`` edits the document it was handed and returns
      anything that is not a state-shaped ``dict`` (usually ``None``). The
      loaded object is persisted, and the return value is passed back to the
      caller untouched.
    * **replace** — ``fn`` returns a *rebuilt* document (a ``dict`` carrying
      ``work_items``/``issues``). That document is persisted instead of the one
      that was loaded.

    The replace half used to be dropped silently: a mutator that rebuilt the
    document got its work thrown away and the command still exited 0. A
    ``dict`` that is *not* state-shaped raises instead of being written, because
    ``ensure_state_defaults`` would fill in the missing keys and turn a stray
    return value into an empty state file.
    """
    if result is None or result is state:
        return state
    if isinstance(result, dict):
        if not any(key in result for key in _STATE_DOCUMENT_KEYS):
            raise TypeError(
                "mutate_state: fn returned a dict that is not a state document "
                f"(no {' or '.join(_STATE_DOCUMENT_KEYS)} key). Mutate the "
                "document in place and return None, or return a full state "
                "document to replace it."
            )
        return cast(StateModel, result)
    return state


def run_locked_state_door(
    *,
    state_path: Path,
    fn: Callable[..., T],
    preview_loader: Callable[[Path], StateModel] | None,
    load_state: Callable[[Path], StateModel],
    refuse_forward: Callable[[StateModel, Path], None],
    serialize: Callable[[StateModel], str],
    commit: Callable[[str], None],
    paired_plan: bool = False,
) -> T:
    """Run one locked state mutation transaction.

    With a preview loader, the mutator sees the in-memory locked preview and
    its adopted result is refused and serialized before the ordinary loader
    performs real recovery, so a refusal or invalid result leaves recovery
    artifacts untouched. Without one, the original ``load_state`` -> mutate ->
    serialize path is preserved exactly.
    """
    if preview_loader is not None:
        state = preview_loader(state_path)
        if paired_plan:
            refuse_forward(state, state_path)
            plan = state["plan"]
            result = _run_paired(
                cast(Callable[[StateModel, PlanModel], T], fn), state, plan
            )
        else:
            refuse_forward(state, state_path)
            result = fn(state)
        document = _adopt_mutator_result(state, result) if not paired_plan else state
        refuse_forward(document, state_path)
        content = serialize(document)
        refuse_forward(load_state(state_path), state_path)
        commit(content)
        return result

    state = load_state(state_path)
    if paired_plan:
        plan = state["plan"]
        result = _run_paired(
            cast(Callable[[StateModel, PlanModel], T], fn), state, plan
        )
    else:
        refuse_forward(state, state_path)
        result = fn(state)
    document = _adopt_mutator_result(state, result) if not paired_plan else state
    content = serialize(document)
    commit(content)
    return result


def _run_paired(
    fn: Callable[[StateModel, PlanModel], T],
    state: StateModel,
    plan: PlanModel,
) -> T:
    result = fn(state, plan)
    if not isinstance(state.get("plan"), dict):
        state["plan"] = plan
    return result
