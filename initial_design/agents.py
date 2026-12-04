"""AutoGen roles and the control loop for one public blackboard."""
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from autogen_core import AgentId, MessageContext, RoutedAgent, SingleThreadedAgentRuntime, message_handler
from autogen_core.models import ChatCompletionClient
from autogen_core.tools import FunctionTool

from .charts import DEFAULT_GRAPH_DIR, Graph, generate_graph, text_only
from .cihi import Place, Places
from .family import DEFINITIONS, FUNCTION_PAIR, RESIDENT_SCOPE, Definition, ExplanationRequest, explain, functioning_explanation
from .questions import local_cihi_request
from .results_detail import with_detail
from .trends import Evidence, Feedback, Query, RateTable, evaluate, parse_question, render


@dataclass(frozen=True)
class Question:
    text: str


@dataclass(frozen=True)
class Answer:
    status: str
    text: str
    graph: Graph | None = None


@dataclass(frozen=True)
class Activity:
    result: str


class Post(BaseModel, frozen=True):
    author: str
    content: Question | Query | Evidence | ExplanationRequest | Definition | Feedback | Activity | Answer
    tool: str | None = None


T = TypeVar("T")


class Board(BaseModel, frozen=True):
    posts: tuple[Post, ...]
    max_queries: int
    source_reads: int | None = None

    def latest(self, kind: type[T]) -> T:
        for post in reversed(self.posts):
            if isinstance(post.content, kind):
                return post.content
        raise LookupError(f"The board has no {kind.__name__} entry.")

    @property
    def query_count(self) -> int:
        if self.source_reads is not None:
            return self.source_reads
        return sum(isinstance(post.content, (Evidence, Definition)) for post in self.posts)


class Interaction(RoutedAgent):
    """Local policy used when a tool-calling model is unavailable."""

    def __init__(self, metrics: tuple[str, ...], coverage: dict[str, tuple[int, int]], graph_dir: Path,
                 places: Places, place_coverage: dict[Place, dict[str, tuple[int, int]]], cihi: bool):
        super().__init__("Helps the user answer their question using available evidence.")
        self.metrics = metrics
        self.coverage = coverage
        self.graph_dir = graph_dir
        self.places, self.place_coverage, self.cihi = places, place_coverage, cihi

    def interpret(self, question: str) -> Query | ExplanationRequest:
        if self.cihi:
            return local_cihi_request(question, self.metrics, self.places, self.place_coverage)
        return parse_question(question, self.metrics, self.coverage)

    @message_handler
    async def act(self, message: Board, ctx: MessageContext) -> Post:
        board = message
        latest = board.posts[-1].content
        if isinstance(latest, Question):
            try:
                query = self.interpret(latest.text)
            except ValueError as error:
                return Post(author=self.id.type, content=Answer("clarify", str(error)))
            if isinstance(query, ExplanationRequest) and query.metric is None:
                return Post(author=self.id.type, content=Answer("accepted", RESIDENT_SCOPE))
            return Post(author=self.id.type, content=query)

        feedback = board.latest(Feedback)
        if feedback.verdict == "accept" and isinstance(board.posts[-2].content, Definition):
            request = board.latest(ExplanationRequest)
            text = functioning_explanation() if request.other_metric else explain(request, board.latest(Definition))
            answer = Answer("accepted", (text + "\n" + request.followup).strip())
        elif feedback.verdict == "accept":
            query, evidence = board.latest(Query), board.latest(Evidence)
            question = board.latest(Question).text
            graph = None if text_only(question) else await generate_graph(query, evidence, self.graph_dir, ctx.cancellation_token)
            # text = render(query, evidence)
            text = with_detail(render(query, evidence), query, evidence)
            if {query.metric, query.other_metric} == set(FUNCTION_PAIR):
                text += "\n" + functioning_explanation()
            elif query.place and query.metric in DEFINITIONS and not query.other_metric:
                definition = DEFINITIONS[query.metric]
                text += f"\n{definition.meaning} CIHI definition — {definition.url}"
            return Post(author=self.id.type, content=Answer("accepted", text, graph),
                        tool="draw_graph" if graph else None)
        else:
            text = feedback.reason
            evidence = board.posts[-2].content
            if isinstance(evidence, Evidence):
                if evidence.points:
                    text += "\nAvailable observations: " + ", ".join(f"{p.period or p.year} {p.rate}%" for p in evidence.points)
                if evidence.source:
                    text += f"\nSource: {evidence.source}"
            answer = Answer("insufficient", text)
        return Post(author=self.id.type, content=answer)


class QueryAgent(RoutedAgent):
    def __init__(self, table: RateTable):
        super().__init__("Finds source material that can answer the question on the shared board.")
        self.lookup_rates = FunctionTool(table.lookup, "Retrieve reported rates for the requested metric(s) and years.",
                                         name="lookup_rates")

    @message_handler
    async def act(self, message: Board, ctx: MessageContext) -> Post:
        board = message
        request = board.posts[-1].content
        if isinstance(request, ExplanationRequest):
            return Post(author=self.id.type, content=DEFINITIONS[request.metric])
        annual = isinstance(board.posts[-1].content, Feedback)
        evidence = await self.lookup_rates.run_json(
            {"query": asdict(board.latest(Query)), "annual": annual}, cancellation_token=ctx.cancellation_token)
        return Post(author=self.id.type, content=evidence, tool=self.lookup_rates.name)


class Evaluation(RoutedAgent):
    def __init__(self):
        super().__init__("Decides whether the available evidence supports the answer being considered.")

    @message_handler
    async def act(self, message: Board, ctx: MessageContext) -> Post:
        board = message
        current = board.posts[-1].content
        if isinstance(current, Definition):
            expected = DEFINITIONS.get(board.latest(ExplanationRequest).metric)
            if current == expected:
                feedback = Feedback("accept", "The definition matches the requested CIHI indicator.")
            else:
                feedback = Feedback("insufficient", "The definition does not match the requested CIHI indicator.")
        else:
            feedback = evaluate(board.latest(Query), board.latest(Evidence),
                                can_retry=board.query_count < board.max_queries)
        return Post(author=self.id.type, content=feedback)


def next_role(board: Board) -> str:
    last = board.posts[-1].content
    if isinstance(last, (Query, ExplanationRequest)) or (isinstance(last, Feedback) and last.verdict == "request_annual"):
        return "query"
    if isinstance(last, (Evidence, Definition)):
        return "evaluation"
    return "interaction"


async def run(question: str, table: RateTable, *, max_queries: int | None = None,
              client: ChatCompletionClient | None = None, graph_dir: Path = DEFAULT_GRAPH_DIR) -> Board:
    model_tools = client is not None and client.model_info["function_calling"]
    if max_queries is None:
        max_queries = 8 if model_tools else 2
    if max_queries < 1:
        raise ValueError("max_queries must be positive")
    if model_tools:
        from .deliberation import collaborate
        board = await collaborate(question, table, client, graph_dir, max_queries)
        if board.latest(Answer).status == "accepted" or board.query_count >= max_queries:
            return board
        local = await run(question, table, max_queries=max_queries - board.query_count, graph_dir=graph_dir)
        if local.latest(Answer).status == "accepted":
            return Board(posts=(*board.posts[:-1], Post(author="coordinator", content=Activity("Used the offline evidence tools.")),
                                *local.posts[1:]), max_queries=max_queries, source_reads=board.query_count + local.query_count)
        return board
    runtime = SingleThreadedAgentRuntime()
    metrics = tuple(table.titles or table.series)
    place_coverage = {place: table.coverage(place) for place in table.locations}
    await Interaction.register(runtime, "interaction", lambda: Interaction(
        metrics, table.coverage(None), graph_dir, table.places, place_coverage, "Indicator" in table.columns))
    await QueryAgent.register(runtime, "query", lambda: QueryAgent(table))
    await Evaluation.register(runtime, "evaluation", Evaluation)
    board = Board(posts=(Post(author="user", content=Question(question)),), max_queries=max_queries)
    runtime.start()
    try:
        while not isinstance(board.posts[-1].content, Answer):
            role = next_role(board)
            post = await runtime.send_message(board, AgentId(role, "session"))
            board = Board(posts=(*board.posts, post), max_queries=max_queries)
        return board
    finally:
        await runtime.close()
