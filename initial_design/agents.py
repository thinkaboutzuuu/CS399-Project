"""AutoGen roles and the control loop for one public blackboard."""
import asyncio
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from autogen_core import AgentId, CancellationToken, MessageContext, RoutedAgent, SingleThreadedAgentRuntime, message_handler
from autogen_core.models import ChatCompletionClient
from autogen_core.tools import FunctionTool

from .charts import DEFAULT_GRAPH_DIR, Graph, generate_graph, text_only
from .cihi import Place, Places
from .family import DEFINITIONS, FUNCTION_PAIR, RESIDENT_SCOPE, Definition, ExplanationRequest, explain, functioning_explanation
from .home_reports import HomeReport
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
    analysis: dict | None = None


@dataclass(frozen=True)
class Activity:
    result: str


class Post(BaseModel, frozen=True):
    author: str
    content: Question | Query | Evidence | HomeReport | ExplanationRequest | Definition | Feedback | Activity | Answer
    tool: str | None = None


Trace = Callable[[Post], None]
T = TypeVar("T")


class Board(BaseModel, frozen=True):
    posts: tuple[Post, ...]
    max_queries: int
    source_reads: int | None = None
    route: str | None = None
    resolved_question: str | None = None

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
            text = with_detail(render(query, evidence), query, evidence)
            graph, status = None, "accepted"
            if not text_only(question):
                try:
                    graph = await generate_graph(query, evidence, self.graph_dir, ctx.cancellation_token)
                except (OSError, ImportError, RuntimeError, ValueError):
                    text += "\nThe chart could not be created. The reported values are still available."
                    status = "partial"
            extreme = re.match(r"Show the (lowest|highest) annual rate for ", question, re.I)
            if extreme and not query.other_metric:
                choose = min if extreme[1].lower() == "lowest" else max
                rate = choose(point.rate for point in evidence.points)
                years = ", ".join(str(point.period or point.year) for point in evidence.points if point.rate == rate)
                text = f"The {extreme[1].lower()} reported rate was {rate}% in {years}.\n{text}"
            if {query.metric, query.other_metric} == set(FUNCTION_PAIR):
                text += "\n" + functioning_explanation()
            elif query.place and query.metric in DEFINITIONS and not query.other_metric:
                definition = DEFINITIONS[query.metric]
                text += f"\n{definition.meaning} CIHI definition — {definition.url}"
            return Post(author=self.id.type, content=Answer(status, text, graph),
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
              client: ChatCompletionClient | None = None, graph_dir: Path = DEFAULT_GRAPH_DIR,
              history: tuple[dict, ...] = (), context: dict[str, str] | None = None,
              local_question: str | None = None, provider: str | None = None,
              trace: Trace | None = None, cancellation_token: CancellationToken | None = None,
              review_mode: str = "standard") -> Board:
    cancellation_token = cancellation_token or CancellationToken()
    model_tools = client is not None and client.model_info["function_calling"]
    # Keep enough of the default budget for a local lookup and its annual follow-up.
    recovery_reads = 2 if model_tools and max_queries is None else 0
    if max_queries is None:
        max_queries = 8 if model_tools else 2
    if max_queries < 1:
        raise ValueError("max_queries must be positive")
    if model_tools:
        from .deliberation import collaborate
        board = await collaborate(question, table, client, graph_dir, max_queries - recovery_reads,
                                  history, context, provider, trace, cancellation_token, review_mode=review_mode)
        board = board.model_copy(update={"max_queries": max_queries})
        if board.route == "coverage" or board.latest(Answer).status in {"accepted", "partial"} or board.query_count >= max_queries:
            return board
        recovery_question = local_question if local_question and local_question != question else board.resolved_question or question
        local = await run(recovery_question, table, max_queries=max_queries - board.query_count,
                          history=history, context=context, graph_dir=graph_dir, cancellation_token=cancellation_token)
        if (local.route == "coverage" or local.latest(Answer).status in {"accepted", "partial"}
                or any(p.tool == "model_unavailable" for p in board.posts)):
            recovery = Post(author="coordinator", tool="local_recovery", content=Activity("Used the offline evidence tools."))
            posts = (recovery, *local.posts[1:])
            if trace:
                for post in posts:
                    trace(post)
            return Board(posts=(*board.posts[:-1], *posts), max_queries=max_queries,
                         source_reads=board.query_count + local.query_count, route=local.route,
                         resolved_question=local.resolved_question or recovery_question)
        return board
    question = local_question or question
    start = Post(author="user", content=Question(question))
    if trace:
        trace(start)
    if table.locations and (table.workbook_rows is not None or re.search(r"\bpeers?\b", question, re.I)):
        # Offline and recovery use the very same computation and delivery checks.
        from .deliberation import Workspace
        work = Workspace(question, table, graph_dir, max_queries, history, context, None)
        work.trace = trace
        if result := work.coverage_board():
            return result
        if work.correlation_pair or work.view or (work.population_peers and not work.ambiguities and work.topic_indicators()):
            try:
                if work.correlation_pair:
                    result = await asyncio.to_thread(work.test_correlation, list(work.correlation_pair))
                    work.record("analysis", "test_correlation", result)
                elif work.view:
                    result = await asyncio.to_thread(work.read_view)
                    work.record("query", "indicator_series", result)
                else:
                    scope = "all" if re.search(r"\b(nationally|across canada|all reporting homes)\b", question, re.I) else "province"
                    result = await asyncio.to_thread(work.lookup_peer_comparison, scope=scope)
                    work.record("analysis", "lookup_peer_comparison", result)
                finding = work.findings["E1"]
                work.endorse(finding.summary or finding.report.summary, ["E1"])
                await asyncio.to_thread(work.publish)
            except ValueError as exc:
                work.answer = Answer("insufficient", str(exc))
            finally:
                work.database.close()
            work.add_post(Post(author="interaction", content=work.answer))
            return Board(posts=tuple(work.posts), max_queries=max_queries, source_reads=work.source_reads,
                         route=work.route, resolved_question=work.resolved_question)
    if question.strip().casefold().rstrip("!.?") in {"hi", "hello", "hey", "thanks", "thank you"}:
        reply = ("You're welcome." if question.strip().casefold().startswith("thank") else
                 "Hi! I can help you explore long-term care rates, compare results and create charts.")
        post = Post(author="interaction", content=Answer("accepted", reply))
        if trace:
            trace(post)
        return Board(posts=(start, post), max_queries=max_queries)
    runtime = SingleThreadedAgentRuntime()
    metrics = tuple(table.titles or table.series)
    place_coverage = {place: table.coverage(place) for place in table.locations}
    await Interaction.register(runtime, "interaction", lambda: Interaction(
        metrics, table.coverage(None), graph_dir, table.places, place_coverage, "Indicator" in table.columns))
    await QueryAgent.register(runtime, "query", lambda: QueryAgent(table))
    await Evaluation.register(runtime, "evaluation", Evaluation)
    board = Board(posts=(start,), max_queries=max_queries)
    runtime.start()
    try:
        while not isinstance(board.posts[-1].content, Answer):
            role = next_role(board)
            post = await runtime.send_message(board, AgentId(role, "session"), cancellation_token=cancellation_token)
            if trace:
                trace(post)
            board = board.model_copy(update={"posts": (*board.posts, post)})
        return board
    except asyncio.CancelledError:
        cancellation_token.cancel()
        await runtime.stop_when_idle()
        raise
    finally:
        await runtime.close()
