"""Gemini-backed ffstudio assistant with validated, session-scoped graph tools."""

from __future__ import annotations

import dataclasses
import re
from typing import Self

import pydantic
from pydantic_ai import Agent, RunContext
from pydantic_ai.exceptions import AgentRunError, ModelRetry, UsageLimitExceeded
from pydantic_ai.models import Model
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.usage import UsageLimits

from ...contracts.studio import (
    GraphList,
    SavedGraphView,
    StudioAIDescription,
    StudioAIGraphView,
    StudioAIRequest,
    StudioAIResult,
    StudioAIStatus,
)
from ...video.ffmpeg.filtergraph import (
    FilterGraphDoc,
    FilterNode,
    FilterSpec,
    FilterSummary,
    NodePads,
)
from ...video.ffmpeg.filtergraph.catalog import UnknownFilterError
from ...video.ffmpeg.filtergraph.model import Node
from ...video.ffmpeg.filtergraph.syntax import parse_named_option_blob
from ..errors import StudioAIError, StudioAIUnavailableError
from ..site_settings import LiveSettings
from .service import StudioService

GEMINI_MODEL = "gemini-3.5-flash-lite"
ASSIST_TIMEOUT_SECONDS = 90.0
ASSIST_REQUEST_LIMIT = 20
ASSIST_TOOL_CALL_LIMIT = 40

_ASSIST_INSTRUCTIONS = """
You are the ffstudio filtergraph assistant. The user can ask questions about the
currently loaded graph, request targeted edits, or ask for an entirely new graph.

Always call `read_filtergraph` first. Use `search_filters` and
`inspect_filter` before choosing unfamiliar ffmpeg filters. Use
`list_saved_graphs` and `read_saved_graph` only when a reusable library graph
would be useful.

To change the workflow, construct a complete FilterGraphDoc and call
`replace_filtergraph`. Preserve nodes, edges, positions, notes, parameters, and
options that the request does not need to change. For a wholly new workflow,
create complete input, filter, and output nodes with valid pads and links.
Set stable node IDs and sensible positions. Every edge's source_pad and
target_pad MUST use the exact `key` from the graph view's `pads` map. Pad `name`
values are descriptive only; for ordinary filters the key is usually "0".
FilterNode.args is only for literal positional values such as "2" or
"PTS/2". Put every name=value filter assignment in FilterNode.options, for
example options={"inputs": "2", "normalize": "0"} for amix; never put a whole
option string in args.
Graph parameters inside filter values must be written as `{parameter_name}`.
For one playback factor, a video timestamp expression can use
`PTS/{speed}` while audio tempo uses `{speed}`. Never claim a graph changed
unless the replacement tool accepts it.

For questions, explain the result in everyday language and do not call
`replace_filtergraph`. For a request such as 2x playback speed, preserve both
picture and sound: use a video speed adjustment and an audio tempo adjustment
when the graph has audio. Keep the final answer short and mention important
tradeoffs or assumptions.
"""

_DESCRIPTION_INSTRUCTIONS = """
Describe one ffstudio filtergraph for a regular person who does not know ffmpeg.
Use plain language, explain what happens to the media and when the graph is
useful. Avoid filter names, pad labels, and implementation jargon. Do not make
claims beyond the graph supplied. Write 2-4 short sentences, no more than 600
characters.
"""


@dataclasses.dataclass(slots=True)
class _StudioSession:
    studio: StudioService
    name: str
    description: str
    graph: FilterGraphDoc
    last_tool_explanation: str = ""


class StudioAIService:
    """Runs Gemini against a validated, per-request ffstudio graph session."""

    studio: StudioService
    model_name: str | None
    _agent: Agent[_StudioSession, str] | None
    _description_agent: Agent[None, str] | None
    _description_cache: dict[tuple[str, int], str]

    def __init__(
        self,
        studio: StudioService,
        model: Model | None = None,
        model_name: str | None = None,
    ) -> None:
        self.studio = studio
        self.model_name = model_name if model is not None else None
        self._agent = None
        self._description_agent = None
        self._description_cache = {}
        if model is not None:
            agent: Agent[_StudioSession, str] = Agent(
                model,
                deps_type=_StudioSession,
                instructions=_ASSIST_INSTRUCTIONS,
                name="ffstudio-assistant",
                retries=2,
            )
            agent.tool(name="read_filtergraph")(self._read_filtergraph)
            agent.tool(name="search_filters")(self._search_filters)
            agent.tool(name="inspect_filter")(self._inspect_filter)
            agent.tool(name="check_filtergraph")(self._check_filtergraph)
            agent.tool(name="replace_filtergraph")(self._replace_filtergraph)
            agent.tool(name="list_saved_graphs")(self._list_saved_graphs)
            agent.tool(name="read_saved_graph")(self._read_saved_graph)
            self._agent = agent
            description_agent: Agent[None, str] = Agent(
                model,
                instructions=_DESCRIPTION_INSTRUCTIONS,
                name="ffstudio-description",
                retries=1,
            )
            self._description_agent = description_agent

    @classmethod
    def from_gemini(
        cls,
        studio: StudioService,
        api_key: pydantic.SecretStr | None,
    ) -> Self:
        """Build an enabled assistant only when a non-empty Gemini key is configured."""
        if api_key is None or not api_key.get_secret_value().strip():
            return cls(studio)
        provider = GoogleProvider(api_key=api_key.get_secret_value())
        return cls(
            studio,
            GoogleModel(GEMINI_MODEL, provider=provider),
            model_name=GEMINI_MODEL,
        )

    def status(self) -> StudioAIStatus:
        """Report whether the assistant is available without exposing credentials."""
        return StudioAIStatus(enabled=self._agent is not None, model=self.model_name)

    async def assist(self, request: StudioAIRequest) -> StudioAIResult:
        """Answer a question or apply a validated graph edit requested by the user."""
        agent = self._require_agent()
        session = _StudioSession(
            studio=self.studio,
            name=request.name,
            description=request.description,
            graph=request.graph,
        )
        try:
            result = await agent.run(
                request.prompt,
                deps=session,
                usage_limits=UsageLimits(
                    request_limit=ASSIST_REQUEST_LIMIT,
                    tool_calls_limit=ASSIST_TOOL_CALL_LIMIT,
                ),
                timeout=ASSIST_TIMEOUT_SECONDS,
            )
        except (AgentRunError, TimeoutError) as error:
            detail = self._validation_detail(error)
            raise StudioAIError(
                detail
                or "The AI assistant could not complete this request. Try a more specific prompt."
            ) from error
        compiled = await self.studio.compile(session.graph)
        changed = session.graph != request.graph
        if changed and not compiled.ok:
            raise StudioAIError("The AI assistant did not leave a valid filtergraph.")
        return StudioAIResult(
            message=result.output.strip(),
            changed=changed,
            graph=session.graph if changed else None,
            issues=compiled.issues,
        )

    async def describe_saved(self, graph_id: str) -> StudioAIDescription:
        """Generate and cache a plain-language description of one saved graph."""
        graph = await self.studio.get_graph(graph_id)
        key = (graph.id, graph.revision)
        if cached := self._description_cache.get(key):
            return StudioAIDescription(
                graph_id=graph.id,
                revision=graph.revision,
                description=cached,
            )
        description = (await self._describe(graph)).strip()
        if not description:
            raise StudioAIError("The AI assistant returned an empty graph description.")
        self._description_cache[key] = description
        return StudioAIDescription(
            graph_id=graph.id,
            revision=graph.revision,
            description=description,
        )

    async def _describe(self, graph: SavedGraphView) -> str:
        agent = self._require_description_agent()
        view = await self._graph_view(
            _StudioSession(
                studio=self.studio,
                name=graph.name,
                description=graph.description,
                graph=graph.graph,
            )
        )
        try:
            result = await agent.run(
                view.model_dump_json(),
                usage_limits=UsageLimits(request_limit=3, tool_calls_limit=0),
                timeout=ASSIST_TIMEOUT_SECONDS,
            )
        except (AgentRunError, TimeoutError) as error:
            raise StudioAIError(
                "The AI assistant could not describe this graph. Try again shortly."
            ) from error
        return result.output

    def _require_agent(self) -> Agent[_StudioSession, str]:
        if self._agent is None:
            raise StudioAIUnavailableError(
                "Add a Gemini API key in the settings to use the ffstudio assistant."
            )
        return self._agent

    @staticmethod
    def _validation_detail(error: BaseException) -> str | None:
        cause: BaseException | None = error
        while cause is not None:
            if isinstance(cause, ModelRetry):
                return f"The AI assistant could not make a valid graph: {cause.message}"
            if isinstance(cause, UsageLimitExceeded):
                return (
                    "This request was more complex than the assistant's safety limit. "
                    "Break it into smaller edits or name the filters/output streams you want."
                )
            cause = cause.__cause__
        return None

    def _require_description_agent(self) -> Agent[None, str]:
        if self._description_agent is None:
            raise StudioAIUnavailableError(
                "Add a Gemini API key in the settings to generate graph descriptions."
            )
        return self._description_agent

    async def _read_filtergraph(
        self,
        ctx: RunContext[_StudioSession],
    ) -> StudioAIGraphView:
        """Read the exact editable graph plus semantic compiler information."""
        return await self._graph_view(ctx.deps)

    async def _search_filters(
        self,
        ctx: RunContext[_StudioSession],
        query: str,
        limit: int = 40,
    ) -> list[FilterSummary]:
        """Search the local ffmpeg filter catalog by name, purpose, and category.

        Args:
            ctx: The graph-scoped tool context.
            query: Plain-language task or filter name to search for.
            limit: Maximum matches to return, up to 100.
        """
        catalog = await ctx.deps.studio.filters()
        terms = [part.casefold() for part in query.split() if part]
        ranked: list[tuple[int, FilterSummary]] = []
        for summary in catalog.filters:
            text = (
                f"{summary.name} {summary.description} {summary.category}"
            ).casefold()
            score = sum(term in text for term in terms)
            if not terms or score:
                ranked.append((score + (2 if summary.popular else 0), summary))
        ranked.sort(key=lambda item: (-item[0], item[1].name))
        return [item for _, item in ranked[: max(1, min(limit, 100))]]

    async def _inspect_filter(
        self,
        ctx: RunContext[_StudioSession],
        name: str,
    ) -> FilterSpec:
        """Read one local filter's pads, options, defaults, and availability.

        Args:
            ctx: The graph-scoped tool context.
            name: Exact ffmpeg filter name.
        """
        return await ctx.deps.studio.filter_spec(name)

    async def _check_filtergraph(
        self,
        ctx: RunContext[_StudioSession],
        graph: FilterGraphDoc,
    ) -> StudioAIGraphView:
        """Compile a candidate graph without changing the current editor session.

        Args:
            ctx: The graph-scoped tool context.
            graph: Complete candidate editor document to validate.
        """
        graph = await self._normalize_graph(ctx.deps, graph)
        session = dataclasses.replace(ctx.deps, graph=graph)
        return await self._graph_view(session)

    async def _replace_filtergraph(
        self,
        ctx: RunContext[_StudioSession],
        graph: FilterGraphDoc,
        explanation: str,
    ) -> StudioAIGraphView:
        """Replace the session graph after compiler validation.

        Args:
            ctx: The graph-scoped tool context.
            graph: Complete replacement document, including unchanged nodes and edges.
            explanation: Brief explanation of the change for the assistant's final answer.
        """
        graph = await self._normalize_graph(ctx.deps, graph)
        view = await self._graph_view(dataclasses.replace(ctx.deps, graph=graph))
        if not view.valid:
            messages = "; ".join(
                issue.message for issue in view.issues if issue.level == "error"
            )
            raise ModelRetry(f"The replacement graph is invalid: {messages}")
        ctx.deps.graph = graph
        ctx.deps.last_tool_explanation = explanation
        return view

    async def _list_saved_graphs(
        self,
        ctx: RunContext[_StudioSession],
    ) -> GraphList:
        """List reusable saved graphs and their input/output interfaces."""
        page = await ctx.deps.studio.list_graphs()
        return GraphList(items=page.items[:50])

    async def _read_saved_graph(
        self,
        ctx: RunContext[_StudioSession],
        graph_id: str,
    ) -> SavedGraphView:
        """Read one saved graph so it can be used or understood.

        Args:
            ctx: The graph-scoped tool context.
            graph_id: Stable library graph identifier.
        """
        return await ctx.deps.studio.get_graph(graph_id)

    async def _graph_view(self, session: _StudioSession) -> StudioAIGraphView:
        compiled = await session.studio.compile(session.graph)
        return StudioAIGraphView(
            name=session.name,
            description=session.description,
            graph=session.graph,
            pads=compiled.pads,
            valid=compiled.ok,
            filter_complex=compiled.filter_complex if compiled.ok else "",
            command=compiled.command if compiled.ok else "",
            issues=compiled.issues,
        )

    async def _normalize_graph(
        self,
        session: _StudioSession,
        graph: FilterGraphDoc,
    ) -> FilterGraphDoc:
        """Accept semantic pad names and parameter references from an AI-generated graph."""
        names = sorted((param.name for param in graph.params), key=len, reverse=True)
        nodes = []
        for node in graph.nodes:
            if isinstance(node, FilterNode):
                node = await self._normalize_filter_options(session, node)
            nodes.append(self._normalize_parameter_references(node, names))
        graph = graph.model_copy(update={"nodes": nodes})
        compiled = await session.studio.compile(graph)
        normalized_edges = [
            edge.model_copy(
                update={
                    "source_pad": self._pad_key(
                        compiled.pads.get(edge.source),
                        edge.source_pad,
                        inputs=False,
                    ),
                    "target_pad": self._pad_key(
                        compiled.pads.get(edge.target),
                        edge.target_pad,
                        inputs=True,
                    ),
                }
            )
            for edge in graph.edges
        ]
        return graph.model_copy(update={"edges": normalized_edges})

    @staticmethod
    async def _normalize_filter_options(
        session: _StudioSession,
        node: FilterNode,
    ) -> FilterNode:
        """Move option-only blobs generated in args into named filter options."""
        if not node.args:
            return node
        try:
            spec = await session.studio.filter_spec(node.filter)
        except UnknownFilterError:
            return node

        option_names = {name for option in spec.options for name in (option.name, *option.aliases)}
        parsed = [parse_named_option_blob(value, option_names) for value in node.args]
        if any(assignments is None for assignments in parsed):
            return node

        options = dict(node.options)
        existing: set[str] = set()
        for key in (*options, *node.params):
            if option := spec.option(key):
                existing.add(option.name)
        additions: dict[str, str] = {}
        for assignments in parsed:
            assert assignments is not None
            for key, value in assignments:
                canonical_option = spec.option(key)
                assert canonical_option is not None
                if canonical_option.name in existing:
                    return node
                existing.add(canonical_option.name)
                additions[key] = value
        options.update(additions)
        return node.model_copy(update={"args": [], "options": options})

    @staticmethod
    def _pad_key(
        pads: NodePads | None,
        requested: str,
        *,
        inputs: bool,
    ) -> str:
        if pads is None:
            return requested
        options = pads.inputs if inputs else pads.outputs
        if any(pad.key == requested for pad in options):
            return requested
        matches = [
            pad.key for pad in options if pad.name.casefold() == requested.casefold()
        ]
        if len(matches) == 1:
            return matches[0]
        aliases = {"in", "input"} if inputs else {"out", "output"}
        if requested.casefold() in aliases and options:
            return options[0].key
        return requested

    @staticmethod
    def _normalize_parameter_references(node: Node, names: list[str]) -> Node:
        def replace(value: str) -> str:
            for name in names:
                if f"{{{name}}}" not in value:
                    value = re.sub(
                        rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])",
                        f"{{{name}}}",
                        value,
                    )
            return value

        if node.kind != "filter":
            return node.model_copy(
                update={
                    "options": {
                        key: replace(value) for key, value in node.options.items()
                    }
                }
            )
        return node.model_copy(
            update={
                "args": [replace(value) for value in node.args],
                "options": {key: replace(value) for key, value in node.options.items()},
            }
        )


class StudioAssistant:
    """The assistant for the Gemini API key currently in the settings."""

    def __init__(self, studio: StudioService, settings: LiveSettings) -> None:
        self._studio = studio
        self._settings = settings
        self._api_key = settings.gemini_api_key
        self._service = StudioAIService.from_gemini(studio, self._api_key)

    def current(self) -> StudioAIService:
        """The service to use for one request, rebuilt after the key has changed."""
        if self._settings.gemini_api_key != self._api_key:
            self._api_key = self._settings.gemini_api_key
            self._service = StudioAIService.from_gemini(self._studio, self._api_key)
        return self._service
