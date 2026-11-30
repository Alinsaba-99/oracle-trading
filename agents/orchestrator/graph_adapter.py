"""WorkflowEngine protocol and adapter for the explicit MAS graph."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agents.orchestrator.graph import MASGraph


@runtime_checkable
class WorkflowEngine(Protocol):
    """Graph interface used by the orchestrator."""

    async def run(self, initial_state: dict[str, Any]) -> dict[str, Any]:
        """Run the workflow with the given initial state."""


class GraphWorkflowEngine:
    """Wrap the explicit MAS graph behind the WorkflowEngine protocol."""

    def __init__(self, app: MASGraph) -> None:
        self._app = app

    async def run(self, initial_state: dict[str, Any]) -> dict[str, Any]:
        """Run the graph asynchronously with *initial_state*."""
        return await self._app.ainvoke(initial_state)


# Compatibility import for the historical MAS experiment, until the agent cutover.
LangGraphWorkflowEngine = GraphWorkflowEngine
