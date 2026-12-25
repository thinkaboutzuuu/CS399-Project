"""Model-chosen work on a shared board, with source-backed tools and a bounded scheduler."""
import asyncio
import json
import re
from collections import defaultdict
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter
from typing import Literal
from uuid import uuid4

from autogen_core import AgentId, CancellationToken, FunctionCall, MessageContext, RoutedAgent, SingleThreadedAgentRuntime, message_handler
from autogen_core.models import (AssistantMessage, ChatCompletionClient, FunctionExecutionResult,
                                 FunctionExecutionResultMessage, SystemMessage, UserMessage)
from autogen_core.tools import FunctionTool
from openai import APIError, UnprocessableEntityError

from .association import annual_association
from .analysis_tools import Grouping, Order, Statistic, summarize_rates
from .agents import Activity, Answer, Board, Post, Question, Trace
from .charts import ChartType, Graph, chart_rule, save_graph, save_home_graph, save_indicator_series, save_record_graph, text_only
from .cihi import HOME_REFERENCE, PROVINCES, Place, words
from .data_workspace import Cohort, DataWorkspace, sql_schema
from .family import DEFINITIONS
from .facility_views import coverage_gap, resolve_view
from .home_reports import HomeReport, HomeRequest, PeerScope, lookup_home_report, lookup_indicator_series, lookup_peer_report, peer_answer, shared_years
from .name_search import NameSearch
from .peer_analysis import PeerAnalysis, analyze_peers, reporting_years
from .peer_report import make_artifacts
from .prompts import ACTION_FORMAT, COORDINATOR, ROLES, SHARED
from .providers import PROVIDERS, provider_error
from .questions import _YEAR, match_metrics, metric_terms, selected_years
from .verification import REVIEW_INSTRUCTION, REVIEW_ASSIGNMENT, evidence_review_state, review_tools
from .workflow_policy import TOOL_POLICY, ModelBudgetExhausted, compact_state
from .trends import Evidence, Query, RateTable, evaluate, fiscal_start, make_query, render


Role = Literal["interaction", "query", "analysis", "evaluation"]
TimeScope = Literal["unspecified", "same_period", "trend"]
MODEL_WAIT_REPORT_SECONDS = 30
RATE_LOOKUPS = {"lookup_rates", "indicator_series", "indicator_table", "lookup_peer_comparison"}


@dataclass(frozen=True)
class Assignment:
    role: Role
    task: str


@dataclass
class Finding:
    """Model-facing text plus optional locally retained data and renderers."""
    text: str
    query: Query | None = None
    evidence: Evidence | None = None
    rows: list[dict[str, str]] | None = None
    truncated: bool = False
    display: str = ""
    report: HomeReport | None = None
    filters: dict[str, list[str]] | None = None
    definitions: tuple[str, ...] = ()
    data: dict | None = None
    summary: str = ""
    analysis: PeerAnalysis | None = None


@dataclass(frozen=True)
class EvidenceScope:
    """Optional coverage checks for explicitly selected observations."""
    places: tuple[str, ...]
    indicators: tuple[str, ...]
    years: tuple[int, ...]
    needs_observations: bool
    all_indicators: bool
    time_scope: TimeScope
    peer_comparison: bool
    peer_scope: PeerScope | None


def encoded(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def tool_arguments(tool: FunctionTool, raw: str) -> dict:
    """Adapt equivalent selectors without dropping filters or choosing among multiple values."""
    args = json.loads(raw)
    params = tool.schema["parameters"]
    fields = params["properties"]
    if not isinstance(args, dict):
        raise ValueError(f"{tool.name} needs an arguments object with keys from {list(fields)}.")

    # A single selection can be used in either a scalar or a list parameter.
    for names in (("place", "places", "series"), ("metric", "metrics", "indicator", "indicators"),
                  ("year", "years"), ("province", "provinces"), ("scope", "peer_scope")):
        target = next((name for name in names if name in fields), None)
        supplied = [name for name in names if name in args]
        if not target or not supplied:
            continue
        if len(supplied) > 1:
            raise ValueError(f"Use only {target} for {tool.name} instead of {supplied}.")
        value = args.pop(supplied[0])
        if isinstance(value, list) and target in ("place", "metric", "year", "scope", "peer_scope"):
            if len(value) != 1:
                raise ValueError(f"{tool.name} needs one {target}. Choose a tool supporting multiple values or split the request.")
            value = value[0]
        args[target] = value

    # Accept one scalar for a list field, including columns and evidence references.
    for name, field in fields.items():
        if name in args and args[name] is None and name not in params.get("required", []):
            del args[name]
        types = {variant.get("type") for variant in field.get("anyOf", [field])}
        if types - {"null"} == {"array"} and isinstance(args.get(name), (str, int)):
            args[name] = [args[name]]
    unknown = sorted(set(args) - set(fields))
    missing = sorted(set(params.get("required", [])) - set(args))
    if unknown or missing:
        raise ValueError(f"{tool.name} received unknown keys {unknown} and is missing required keys {missing}. "
                         f"Allowed keys are {list(fields)}. Correct the arguments before retrying.")
    return args


class Workspace:
    """All mutable state belongs to one question. Evidence IDs refer to actual tool results."""

    def __init__(self, question: str, table: RateTable, directory: Path, budget: int,
                 history: tuple[dict, ...], context: dict[str, str] | None,
                 provider: str | None, trace: Trace | None = None):
        self.question, self.table, self.directory, self.budget = question, table, directory, budget
        self.significance_requested = bool(re.search(r"\bsignifican(?:t|tly|ce)\b|\bstatistically\b|\bp[- ]value", question, re.I))
        self.posts = [Post(author="user", content=Question(question))]
        self.findings: dict[str, Finding] = {}
        self.row_searches = {}
        self.report_searches = {}
        self.attempted_report = False
        self.source_actions: dict[tuple[str, str], tuple[str, bool]] = {}
        self.repeated_source: str | None = None
        self.last_failure: tuple[str, str, str] | None = None
        self.approved: tuple[str, list[str]] | None = None
        self.draft: tuple[str, list[str]] | None = None
        self.intent: dict | None = None
        self.scope: EvidenceScope | None = None
        self.completion_gap: str | None = None
        self.graph: tuple[str, Graph] | None = None
        self.answer: Answer | None = None
        self.route: str | None = None
        self.source_reads = 0
        self.yielded = False
        # Configured providers select tools through JSON. Injected clients may use native tools.
        self.action_error = ""
        self.text_actions = provider is not None
        self.require_review = provider is not None
        self.provider_name = PROVIDERS[provider][0] if provider else "Model service"
        self.model_requests = 0
        self.history, self.context = history, context
        self.metric_aliases = metric_terms(tuple(table.titles or table.series))
        self.metric_aliases.update({words(title): metric for metric, title in table.titles.items()})
        self.metric_search = NameSearch({term: (metric,) for term, metric in self.metric_aliases.items()}, min_letters=4)
        self.resolutions, self.ambiguities = self.resolve_mentions(question)
        self.resolved_question = self.apply_resolutions(question, self.resolutions)
        self.view = resolve_view(self.resolved_question, table, self.history, self.context)
        self.view_ref = None
        self.named_places = self.match_places(self.resolved_question)
        self.named_homes = tuple(p for p in self.named_places if p.level == "Facility")
        self.population_peers = bool(
            not self.named_homes and not HOME_REFERENCE.search(question)
            and re.search(r"\bpeers?\b", question, re.I)
            and re.search(r"\b(homes|facilities|sites|organizations)\b", question, re.I)
            and any(p.level == "Facility" for p in table.locations))
        self.shared_years = shared_years(table, self.named_homes, table.titles)
        self.cohort = (Cohort.discover(table, self.resolved_question)
                       if table.workbook_rows is not None and not self.named_homes
                       and not self.view and not self.population_peers and not HOME_REFERENCE.search(question)
                       else None)
        self.database = DataWorkspace(table, self.cohort)
        self.correlation_pair = ()
        if (self.cohort and not self.ambiguities
                and re.search(r"\b(?:correlat\w*|association|relationship)\b", question, re.I)
                and not re.search(r"\b(?:spearman|kendall|partial|lagged|regression|controlling|adjusting)\b", question, re.I)):
            pair = match_metrics(self.resolved_question, tuple(table.titles))
            if len(pair) == 2:
                self.correlation_pair = tuple(pair)
        self.trace = trace
        if trace:
            trace(self.posts[0])

    def add_post(self, post: Post):
        self.posts.append(post)
        if self.trace:
            self.trace(post)

    def record(self, role: str, tool: str, result: str):
        self.add_post(Post(author=role, tool=tool, content=Activity(result=result)))

    def finish_if_unavailable(self, *, rate_lookup=False):
        """An empty reader-selected window is conclusive. A bad tool guess is repairable."""
        if self.table.workbook_rows is None:
            return False
        if self.view:
            homes, metrics, years = self.view.homes, self.view.metrics, self.view.years
        elif self.cohort and not self.cohort.reporting_years:
            homes = ()
            metrics, years = tuple(self.table.titles), self.cohort.years
        elif self.population_peers or (rate_lookup and _YEAR.search(self.resolved_question)):
            # A custom calculation may need observations outside a standard view.
            # Use dates in the question here too, never an agent's guessed year.
            homes = self.named_homes
            metrics = self.topic_indicators() or tuple(self.table.titles)
            available = {y for h, data in self.table.locations.items() if h.level == "Facility"
                         for m in metrics for y in data.get(m, {})}
            if not available:
                return False
            try:
                years = selected_years(self.resolved_question, available)
            except ValueError:
                return False
        else:
            return False
        gap = coverage_gap(self.table, homes, metrics, years,
                           provinces=self.cohort.provinces if self.cohort else ())
        if not gap:
            return False
        self.spend_read()
        summary, evidence = gap
        if self.view:
            self.resolved_question = self.view.recap()
        self.route = "coverage"
        self.record("query", "coverage", summary)
        self.answer = Answer("insufficient", f"{summary}\n\nSupporting evidence\n{evidence}")
        self.yielded = True
        return True

    def coverage_board(self):
        if not self.finish_if_unavailable():
            return None
        self.add_post(Post(author="interaction", content=self.answer))
        self.database.close()
        return Board(posts=tuple(self.posts), max_queries=self.budget, source_reads=self.source_reads,
                     route=self.route, resolved_question=self.resolved_question)

    async def call_model(self, role: str, client: ChatCompletionClient, messages, **options):
        cap=getattr(self,"model_request_cap",None)
        if cap is not None and self.model_requests >= cap:
            raise ModelBudgetExhausted("Shared model-call cap reached.")
        self.model_requests += 1
        trace = self.trace
        if not trace:
            return await client.create(messages, **options)

        label = f"{self.provider_name} request {self.model_requests}"
        start = perf_counter()
        trace(Post(author=role, tool="model_request", content=Activity(f"Sent {label}.")))

        async def report_wait():
            while True:
                await asyncio.sleep(MODEL_WAIT_REPORT_SECONDS)
                elapsed = round(perf_counter() - start)
                trace(Post(author=role, tool="model_wait", content=Activity(f"Still waiting for {label} after {elapsed}s.")))

        progress = asyncio.create_task(report_wait())
        try:
            response = await client.create(messages, **options)
        finally:
            progress.cancel()
            with suppress(asyncio.CancelledError):
                await progress
        elapsed = perf_counter() - start
        trace(Post(author=role, tool="model_response", content=Activity(f"{label} returned after {elapsed:.1f}s.")))
        return response

    async def request_action(self, role: str, client: ChatCompletionClient, messages, tools, token=None):
        if not self.text_actions:
            try:
                response = await self.call_model(role, client, messages, tools=tools, cancellation_token=token)
                return response.content
            except UnprocessableEntityError:
                self.text_actions = True
                self.record("coordinator", "model_text_actions",
                            f"{self.provider_name} rejected a function-calling request with HTTP 422. Trying JSON tool requests.")

        # The model can select the same tools from text. Tool execution and validation stay local.
        # Capability-first ordering is domain independent: semantic operations before raw
        # SQL/row access, then orchestration actions; all original tools remain available.
        if getattr(self, "review_mode", "standard") == "consolidated":
            source_names={method.__name__ for method in self.source_methods()}
            broad={"run_sql","read_rows","catalog"}
            tools=sorted(tools,key=lambda t: 0 if t.name in source_names-broad else 1 if t.name in broad else 2)
        role_instruction, *conversation = messages
        schemas = []
        for tool in tools:
            schema = tool.schema
            params = schema["parameters"]
            # Older clients supplied optional coverage flags. Keep accepting them, but let
            # the live model describe success in its own words instead of filling a taxonomy.
            if tool.name == "set_intent":
                params["properties"] = {key: params["properties"][key] for key in ("goal", "criteria", "deliverables")}
            params["additionalProperties"] = False
            schemas.append(schema)
        prompt = role_instruction.content + "\n\n" + getattr(self, "action_format", ACTION_FORMAT) + "\n" + encoded(schemas)
        # Keep the board readable instead of escaping its JSON inside another JSON string.
        history = conversation[0].content
        if len(conversation) > 1:
            history += "\nAction history:\n" + encoded([message.model_dump() for message in conversation[1:]])
        if self.last_failure and len(conversation) > 1 and not (role == "evaluation" and getattr(self, "review_mode", "standard") in {"evidence_only", "consolidated"}):
            name, raw, reason = self.last_failure
            history += "\nCorrect the previous attempt or take a different action: " + encoded(
                {"tool": name, "arguments": raw, "feedback": reason})
        response = await self.call_model(role, client,
                                         [SystemMessage(content=prompt), UserMessage(content=history, source="board")],
                                         cancellation_token=token,
                                         extra_create_args={"response_format": {"type": "json_object"}})
        self.action_error = ""
        content = getattr(response, "content", None)
        if isinstance(content, list) and all(isinstance(c, FunctionCall) for c in content):
            return content
        content = content.strip() if isinstance(content, str) else ""
        fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", content, re.DOTALL | re.IGNORECASE)
        try:
            # Accept literal line breaks in SQL strings, then re-encode before tool validation.
            action = json.loads(fenced[1] if fenced else content, strict=False)
            if isinstance(action, str):
                action = json.loads(action)
            if isinstance(action, list) and len(action) == 1:
                action = action[0]
            if not isinstance(action, dict) or set(action) != {"tool", "arguments"}:
                self.action_error = "Missing or extra action fields." if isinstance(action, dict) else "Expected an object."
                return []
            arguments = action["arguments"]
            if isinstance(arguments, str):
                arguments = json.loads(arguments)
            if isinstance(action["tool"], str) and isinstance(arguments, dict):
                return [FunctionCall(id=uuid4().hex, name=action["tool"], arguments=encoded(arguments))]
            self.action_error = "tool must be a string and arguments must be an object."
        except json.JSONDecodeError as exc:
            self.action_error = f"Invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}."
        except (ValueError, RecursionError):
            self.action_error = "Invalid JSON structure."
        return []

    def action_feedback(self):
        hint = 'Return one JSON object with "tool" and "arguments" matching an available schema.'
        if self.last_failure and self.last_failure[0] == "run_sql":
            hint += ' Put the corrected SELECT in {"tool":"run_sql","arguments":{"sql":"..."}}.'
        return f"{self.action_error} {hint}".strip()

    def model_result(self, result: str) -> str:
        """Leave full tables in the workspace and trace. Keep calculations and scope in context."""
        ref = result.partition("]")[0].removeprefix("[")
        finding = self.findings.get(ref)
        if finding is None or len(result) < 1800:
            return result
        if finding.data and finding.data.get("peer_population"):
            return f"[{ref}] {finding.summary}"
        if finding.summary and finding.data:
            data = finding.data
            preview = {k: v for k, v in data.items() if k not in ("rows", "overlap")}
            preview["conclusion"] = finding.summary
            preview["preview"] = data["rows"][:3]
            preview["display"] = "Full ranked rows retained locally. Cite this ID for the table."
            return f"[{ref}] {encoded(preview)}"
        if finding.report:
            data = json.loads(finding.text)
            for row in data["indicators"]:
                for field in ("intervals", "benchmarks"):
                    if not any(row.get(field) or []):
                        row.pop(field, None)
            return f"[{ref}] {encoded(data)}"
        if finding.data and finding.rows and len(result) > 6000:
            data = {**finding.data, "rows": finding.rows[:10], "more_rows": True}
            return f"[{ref}] {encoded(data)}"
        return result

    def state(self) -> str:
        public = [{"by": p.author, "action": p.tool, "result": self.model_result(p.content.result)}
                  for p in self.posts if isinstance(p.content, Activity)]
        prior_requests = [
            {name: turn[name] for name in ("question", "resolvedQuestion", "context", "graph") if turn.get(name)}
            for turn in self.history
        ]
        correction = None
        if self.last_failure:
            name, raw, reason = self.last_failure
            correction = {"tool": name, "arguments": raw, "feedback": reason}
        return encoded({"correct_or_change_previous_action": correction,
                        "request_recap": {"prior_requests": prior_requests, "selected_card": self.context,
                                          "latest_request": self.question},
                        "question": self.question, "recent_turns": self.history[-4:],
                        "resolved_question": self.resolved_question,
                        "name_corrections": self.resolutions, "ambiguous_names": self.ambiguities,
                        "file": self.table.filename, "columns": self.table.columns,
                        "indexed_indicators": list(self.table.titles or self.table.series),
                        "published_place_matches_in_request": [asdict(place) for place in self.named_places],
                        "shared_fiscal_start_years_for_named_homes": self.shared_years,
                        "candidate_topic_indicators": self.topic_indicators(),
                        "requested_rate_table": self.view.selectors() if self.view else None,
                        "cohort": asdict(self.cohort) if self.cohort else None,
                        "sql_tables": sql_schema(bool(self.cohort)) if self.table.workbook_rows is not None else None,
                        "paired_indicators": self.correlation_pair or None,
                        "population_peer_analysis": ("Use lookup_peer_comparison without place or year for full history."
                                                     if self.population_peers else None),
                        "public_board": public, "evidence_ids": list(self.findings),
                        "intent": self.intent, "coverage_checks": asdict(self.scope) if self.scope else None,
                        "next_step": ("Address the review gap." if self.completion_gap else
                                      "Use finish if the evidence answers the request. Only investigate a specific remaining gap."
                                      if self.has_observations() else
                                      "Choose the analysis tool, check the result and post the evidence ID."
                                      if self.cohort and self.intent else
                                      "Plan the calculation with set_intent(goal, criteria)." if self.cohort else
                                      "Choose evidence that answers the request."),
                        "draft": self.draft, "completion_gap": self.completion_gap,
                        "approved_references": self.approved[1] if self.approved else [],
                        "chart_reference": self.graph[0] if self.graph else None,
                        "remaining_source_reads": self.budget - self.source_reads})

    def spend_read(self):
        if self.source_reads >= self.budget:
            raise ValueError("The source-read budget has been used. Work from the existing evidence or state the gap.")
        self.source_reads += 1

    def remember(self, finding: Finding) -> str:
        ref = f"E{len(self.findings) + 1}"
        self.findings[ref] = finding
        return f"[{ref}] {finding.text}"

    def match_places(self, text):
        try:
            return self.table.places.match(text)
        except ValueError:
            return []

    def resolve_mentions(self, text: str) -> tuple[list[dict], list[dict]]:
        """Offer close spellings from the active source while preserving exact mentions."""
        place_mentions = self.table.places.search.mentions(text)
        indicator_mentions = self.metric_search.mentions(text)
        exact = [mention for mention in (*place_mentions, *indicator_mentions) if not mention.approximate]
        fixes, ambiguous = [], []
        for mentions, label in ((place_mentions, lambda place: place.name), (indicator_mentions, str)):
            for match in mentions:
                overlaps = any(match.start < item.end and item.start < match.end for item in exact)
                if not match.approximate or overlaps:
                    continue
                term = text[match.start:match.end]
                names = sorted(label(value) for value in match.candidates)
                if len(names) == 1:
                    fixes.append({"start": match.start, "end": match.end, "typed": term, "published": names[0]})
                else:
                    ambiguous.append({"typed": term, "candidates": names[:8]})
        nonoverlapping = []
        for fix in sorted(fixes, key=lambda item: (item["start"] - item["end"], item["start"])):
            if all(fix["end"] <= item["start"] or item["end"] <= fix["start"] for item in nonoverlapping):
                nonoverlapping.append(fix)
        return nonoverlapping, ambiguous

    @staticmethod
    def apply_resolutions(text: str, fixes: list[dict]) -> str:
        for item in sorted(fixes, key=lambda item: item["start"], reverse=True):
            text = text[:item["start"]] + item["published"] + text[item["end"]:]
        return text

    def catalog(self, search: str = "") -> str:
        """Discover published names and source columns. Search a name, phrase, or request containing multiple names.
        Omit search to resolve names from the reader's request. Use a source lookup for rates or definitions."""
        query = search.strip() or self.question
        fixes, ambiguous = self.resolve_mentions(query) if search.strip() else (self.resolutions, self.ambiguities)
        resolved = self.apply_resolutions(query, fixes)
        q = words(query)
        places = self.match_places(resolved) if search.strip() else self.named_places
        if not places and search.strip():
            places = [place for place in self.table.places.all if q and q in words(place.name)]
        if not places and not search.strip():
            places = [place for place in self.table.places.all if place.level in ("National", "Province/territory")]
        metrics = list(self.table.titles or self.table.series)
        matched = match_metrics(resolved, tuple(metrics))
        indicators = [metric for metric in metrics if metric in matched or (q and q in words(metric))]
        columns = [column for column in self.table.columns if q and q in words(column)]
        if search.strip() and not (places or indicators or columns or ambiguous):
            raise ValueError(f"No published place, indicator or column matched {search!r}. Use a shorter search or the place names in the board context.")
        result = {"source": self.table.filename, "search": query, "columns": columns or self.table.columns,
                  "indicators": indicators or (metrics if not search.strip() else []),
                  "matching_places": len(places), "places": [asdict(p) for p in places[:20]],
                  "corrections": fixes, "ambiguous_names": ambiguous}
        if indicators and not places:
            result["usage"] = "These are indicators. Pass them in metrics. Omit place to compare all homes to peers."
        lines = [f"Source: {self.table.filename}", "Columns: " + ", ".join(self.table.columns)]
        if result["indicators"]:
            lines.append("Indicators: " + ", ".join(result["indicators"]))
        if places:
            listed = ", ".join(f"{p.name} ({p.level})" for p in places[:20])
            lines.append(f"Reporting places ({len(places)} matches): {listed}")
        return self.remember(Finding(encoded(result), display="\n".join(lines), data=result))

    def metric(self, name: str) -> str:
        metrics = tuple(self.table.titles or self.table.series)
        if name in metrics:
            return name
        matches = match_metrics(name, metrics)
        if len(matches) == 1:
            return matches[0]
        alternatives = self.metric_search.candidates(words(name))
        if len(alternatives) == 1 and not matches:
            return next(iter(alternatives))
        if choices := sorted(set(matches) | alternatives):
            raise ValueError(f"{name!r} could refer to {', '.join(choices)}. Choose the requested indicator.")
        raise ValueError("Identify a published indicator using catalog or use read_rows for other measures.")

    def place(self, name: str) -> Place:
        matches = self.table.places.match(name)
        if len(matches) == 1:
            return matches[0]
        choices = set(matches) or self.table.places.search.candidates(words(name))
        if len(choices) == 1:
            return next(iter(choices))
        if choices:
            labels = sorted(f"{place.name} ({place.province or place.level})" for place in choices)
            raise ValueError(f"{name!r} could refer to {', '.join(labels[:8])}. Use the requested place or clarify.")
        raise ValueError(f"Use catalog to find one reporting place matching {name!r}.")

    def lookup_rates(self, metric: str, place: str,
                     kind: Literal["trend", "proportion", "comparison", "relationship", "variation", "net change"] | None = None,
                     start: int | None = None, end: int | None = None, other_metric: str | None = None,
                     other_place: str | None = None, year: int | None = None) -> str:
        """Read indexed percentages. Give a published place (Canada for national), analysis kind and optional fiscal start years.
        Use year for one period or start and end for a range. Defaults to comparison for two series,
        proportion for one year and trend otherwise. Empty place for a simple CSV.
        Compare one indicator across two places with other_place. For an undated facility rate use
        indicator_series to preserve the full reporting history. A proportion is a single observation."""
        if year is not None:
            if start is not None or end is not None:
                raise ValueError("Choose year for one period or start and end for a range.")
            start = end = year
        if kind is None:
            kind = "comparison" if other_place or other_metric else ("proportion" if year is not None else "trend")
        location = self.place(place) if self.table.locations or place else None
        second = self.place(other_place) if other_place else None
        primary = self.metric(metric)
        secondary = self.metric(other_metric) if other_metric else (primary if second else None)
        if second and (kind not in ("relationship", "comparison") or secondary != primary):
            raise ValueError("Compare the same indicator across places or two different indicators at one place.")
        coverage = self.table.coverage(location)
        if second and start is None and end is None:
            other_bounds = self.table.coverage(second).get(primary)
            if not other_bounds or primary not in coverage:
                raise ValueError("There is no common reporting period for this indicator at these places.")
            start, end = max(coverage[primary][0], other_bounds[0]), min(coverage[primary][1], other_bounds[1])
        metric_names = tuple(self.table.titles or self.table.series)
        query = make_query(primary, start, end, kind, metric_names, secondary, coverage, location, second)
        self.spend_read()
        evidence = self.table.lookup(query, annual=kind != "net change")
        decision = evaluate(query, evidence, can_retry=False)
        if decision.verdict != "accept":
            raise ValueError(f"{decision.reason} Available ranges here: {encoded({m: coverage.get(m) for m in (primary, secondary) if m})}.")
        self.add_post(Post(author="query", content=query))
        self.add_post(Post(author="query", content=evidence))
        summary = render(query, evidence)
        result = self.remember(Finding(summary, query, evidence, display=summary.partition("\n")[2]))
        rule = chart_rule(query)
        return f"{result}\nChart options: {', '.join(rule.choices)}. {rule.guidance}"

    def lookup_definitions(self, metrics: list[str]) -> str:
        """Retrieve official CIHI indicator meanings and source URLs. Multiple indicators can be read together."""
        if not metrics:
            raise ValueError("Name at least one indicator.")
        names = list(dict.fromkeys(self.metric(m) for m in metrics))
        if any(m not in DEFINITIONS for m in names):
            raise ValueError("There is no verified definition here for that indicator.")
        self.spend_read()
        definitions = [DEFINITIONS[m] for m in names]
        text = "\n".join(f"{d.title}. {d.meaning} {d.url}" for d in definitions)
        return self.remember(Finding(text, definitions=tuple(names)))

    def facility(self, name: str) -> Place:
        place = self.place(name)
        if place.level != "Facility":
            raise ValueError(f"Use catalog to find one published facility matching {name!r}.")
        return place

    def indicator_table(self, places: list[str], metrics: list[str] | None = None, year: int | None = None) -> str:
        """Directly compare named homes side by side using CIHI risk-adjusted rates in one fiscal year.
        For a head-to-head comparison pass all named homes in places. Resident adjustment is already included.
        Omit metrics for all available indicators and omit year for the latest shared period.
        Includes favorable directions and available confidence intervals and benchmark labels.
        Use indicator_series for annual rates. The table can be charted with bars."""
        homes = tuple(self.facility(name) for name in places)
        if not homes or len(set(homes)) != len(homes):
            raise ValueError("Supply one or more distinct facility names.")
        metric_names = tuple(dict.fromkeys(self.metric(metric) for metric in metrics)) if metrics else tuple(self.table.titles)
        return self.facility_report(homes, metric_names, year)

    def facility_report(self, homes, metrics, year, peer_scope=None):
        """Resolve aliases, defaults and coverage before charging a read or recording evidence."""
        self.attempted_report = True
        periods = shared_years(self.table, homes, metrics)
        if year is not None and year not in periods:
            raise ValueError(f"No common reported measure for {year}–{year + 1}. Available fiscal start years: "
                             f"{periods}. Preserve explicit user dates. For an undated request omit year. "
                             "Use indicator_table with places for direct comparisons.")
        if not periods:
            raise ValueError("No shared reporting period for the selected facilities and measures. "
                             "Check individual coverage with indicator_series.")
        period = periods[-1] if year is None else year
        key = (homes, frozenset(metrics), period, peer_scope)
        if key in self.report_searches:
            self.repeated_source = "lookup_peer_comparison" if peer_scope else "indicator_table"
            self.yielded = True
            return f"This request already returned {self.report_searches[key]}. Use the existing evidence."
        self.spend_read()
        if peer_scope:
            report = lookup_peer_report(homes[0], metrics, period, self.table, peer_scope)
        else:
            report = lookup_home_report(HomeRequest(homes, period, metrics), self.table)
        result = self.remember_report(report)
        self.report_searches[key] = f"E{len(self.findings)}"
        return result

    def indicator_series(self, places: list[str], metrics: list[str] | None = None,
                         start: int | None = None, end: int | None = None, peer_scope: PeerScope | None = None) -> str:
        """Retrieve a time series across several facility indicators in one read, with gaps preserved.
        Omit metrics for all available indicators. Omit start and end to use the available reporting years.
        For one named home, optionally include annual peer medians using province or all reporting homes."""
        homes = tuple(dict.fromkeys(self.facility(name) for name in places))
        if not homes or (start is not None and end is not None and start > end):
            raise ValueError("Name at least one facility and use a chronological fiscal year range.")
        if peer_scope and len(homes) != 1:
            raise ValueError("Select one facility when computing its annual peer medians.")
        names = tuple(dict.fromkeys(self.metric(metric) for metric in metrics)) if metrics else tuple(self.table.titles)
        self.spend_read()
        return self.remember_report(lookup_indicator_series(homes, names, start, end, self.table, peer_scope))

    def matches_rate_request(self, name, args):
        if name == "lookup_peer_comparison":
            return self.view.peer_scope is not None or len(self.view.homes) > 1
        if name == "lookup_rates":
            return args.get("kind") in (None, "proportion", "comparison", "trend")
        if name == "read_rows":
            keys = {"Indicator", "Place or organization", "Time frame"}
            columns = keys | {"Metric value", "Main metric", "Metric", "Unit of measure", "Province/territory",
                              "Reporting level", "Confidence interval lower limit", "Confidence interval upper limit",
                              "Performance comparison"}
            return (set(args.get("filters") or {}) <= keys and set(args.get("columns") or ()) <= columns)
        return name in {"indicator_table", "indicator_series"}

    def select_rate_view(self, name, args):
        """Combine a model's interpretation of an unfamiliar phrase with the reader's dates."""
        if (not self.view and self.named_homes and self.table.workbook_rows is not None
                and name in {"lookup_rates", "indicator_table", "indicator_series"}):
            if name == "lookup_rates" and args.get("kind") not in (None, "proportion", "comparison", "trend"):
                return False
            suggested = args.get("metrics") or [args.get("metric"), args.get("other_metric")]
            if self.scope and self.scope.all_indicators:
                metrics = tuple(self.table.titles)
            else:
                metrics = tuple(self.metric(m) for m in suggested if isinstance(m, str) and m.strip())
            if metrics:
                self.view = resolve_view(self.resolved_question, self.table, self.history, self.context,
                                         suggested_metrics=metrics)
        return self.view is not None and self.matches_rate_request(name, args)

    def read_view(self):
        """Reuse the reader's selection even when an agent proposed just one slice of it."""
        if self.view_ref:
            self.repeated_source, self.yielded = "indicator_series", True
            return f"This request already returned {self.view_ref}. Cite the complete rate table."
        if self.finish_if_unavailable():
            return self.answer.text
        self.spend_read()
        report = self.view.read(self.table)
        result = self.remember_report(report)
        self.view_ref = f"E{len(self.findings)}"
        self.resolved_question = self.view.recap()
        return result

    def remember_report(self, report: HomeReport) -> str:
        if not report.rows:
            raise ValueError(f"{report.summary} Check fiscal start years and the selected measures.")
        result = {"places": [home.name for home in report.request.homes], "year": report.request.year, "source": report.source,
                  "indicators": [asdict(row) for row in report.rows], "summary": report.summary,
                  "notes": report.notes, "limitations": report.limitations, "peer_scope": report.peer_scope}
        if report.peer_comparison:
            # Give the model keyed facts instead of two anonymous positions in a rate array.
            result["indicators"] = list(report.peer_facts())
            result["comparison_basis"] = "One facility versus a cohort median. Compare named homes directly with indicator_table."
        else:
            optional_columns = ("Confidence interval lower limit", "Confidence interval upper limit", "Performance comparison")
            result["unavailable_columns"] = [column for column in optional_columns if column not in self.table.columns]
        return self.remember(Finding(encoded(result), display=report.evidence_text(), report=report, data=result))

    def row_filter(self, column: str, selection: str | list[str]) -> list[str]:
        """Resolve exact names and unambiguous aliases for the two indexed fields."""
        if column == "Indicator":
            aliases = {alias: {self.table.titles[key]} for alias, key in metric_terms(tuple(self.table.titles)).items()}
        elif column == "Place or organization":
            aliases = {alias: {place.name for place in places} for alias, places in self.table.places.aliases.items()}
        else:
            aliases = {}
        choices = [selection] if isinstance(selection, str) else selection
        if isinstance(selection, str) and "," in selection and words(selection) not in aliases:
            parts = [part.strip() for part in selection.split(",")]
            if all(words(part) in aliases for part in parts):
                choices = parts
        if not choices:
            raise ValueError(f"Give at least one value for {column}.")
        resolved = []
        for choice in choices:
            matches = aliases.get(words(choice))
            if not matches and column == "Indicator":
                matches = {self.table.titles[name] for name in self.metric_search.candidates(words(choice))
                           if name in self.table.titles}
            if not matches and column == "Place or organization":
                matches = {place.name for place in self.table.places.search.candidates(words(choice))}
            if matches and len(matches) > 1:
                examples = ", ".join(sorted(matches)[:5])
                raise ValueError(f"{choice!r} matches multiple values for {column}. Choose a published value: {examples}.")
            resolved.append(next(iter(matches)) if matches else choice.strip())
        return list(dict.fromkeys(resolved))

    def latest_common_rows(self, rows, places: frozenset[str]):
        place_index = self.table.columns.index("Place or organization")
        year_index = self.table.columns.index("Time frame")
        by_year = defaultdict(list)
        for row in rows:
            if re.fullmatch(r"\d{4}[–-]\d{4}", row[year_index]):
                by_year[row[year_index]].append(row)
        shared_years = [year for year, group in by_year.items()
                        if places <= {row[place_index].casefold() for row in group}]
        if shared_years:
            return by_year[max(shared_years)]
        return ()

    def read_rows(self, filters: dict[str, str | list[str]] | None = None, columns: list[str] | None = None,
                  limit: int | None = None, latest_common: bool | None = None,
                  places: list[str] | None = None, metrics: list[str] | None = None, year: int | None = None) -> str:
        """Read distinct source rows. Select places and metrics by name and year by fiscal start year.
        Omit columns for place, indicator, period and rate. Use exact board column names for columns
        and extra filters (each value is a string or list of alternatives). Specify each field once.
        Multiple homes default to their latest common year. Set latest_common=false for all periods.
        Limit is 1 to 30. For population rankings or statistics use a full-cohort analysis instead."""
        header = self.table.columns
        cihi = "Indicator" in header
        if columns is None:
            columns = ["Place or organization", "Indicator", "Time frame", "Metric value"] if cihi else list(header)
        filters = dict(filters or {})
        selections = {"Place or organization": places, "Indicator" if cihi else "metric": metrics}
        if year is not None:
            selections["Time frame" if cihi else "year"] = [f"{year}–{year + 1}"] if cihi else [str(year)]
        for field, values in selections.items():
            if values is not None:
                if field in filters:
                    raise ValueError(f"{field} was selected twice. Remove it from filters.")
                filters[field] = values
        if not columns or len(set(columns)) != len(columns) or (limit is not None and not 1 <= limit <= 30):
            raise ValueError("Choose distinct column names and a result limit from 1 to 30.")
        missing_columns = [column for column in columns if column not in header]
        available_columns = [column for column in columns if column in header]
        workbook = self.table.workbook_rows is not None
        unknown = set(filters) - set(header)
        if not workbook or not available_columns:
            unknown.update(missing_columns)
        if unknown:
            source = "workbook" if workbook else "CSV"
            raise ValueError(f"Unknown {source} columns: {', '.join(sorted(unknown))}.")
        filters = {column: self.row_filter(column, choice) for column, choice in filters.items()}
        homes = frozenset(value.casefold() for value in filters.get("Place or organization", []))
        if latest_common is None:
            latest_common = workbook and len(homes) > 1 and "Time frame" not in filters
        if latest_common and (not homes or "Time frame" not in header or "Time frame" in filters):
            raise ValueError("Use latest_common with named reporting places and omit the explicit Time frame filter.")
        columns = available_columns
        if len(homes) > 1 or latest_common:
            columns = list(dict.fromkeys(["Place or organization", "Indicator", "Time frame", *columns]))
            columns = [column for column in columns if column in header]
        limit = limit if limit is not None else (30 if latest_common or len(homes) > 1 else 12)
        predicates = {header.index(column): frozenset(value.casefold() for value in choices)
                      for column, choices in filters.items()}
        # Both dash styles denote the same fiscal period. Keep one year in the evidence.
        if "Time frame" in filters:
            periods = filters["Time frame"]
            predicates[header.index("Time frame")] = frozenset(
                period.replace("-", dash).replace("–", dash).casefold() for period in periods for dash in ("-", "–")
            )
        # Check for an equivalent search after resolving aliases, before spending another read.
        signature = (frozenset(predicates.items()), frozenset(columns), frozenset(missing_columns), limit, latest_common)
        if signature in self.row_searches:
            self.repeated_source, self.yielded = "read_rows", True
            return f"These filters already returned {self.row_searches[signature]}. Use that result or change the evidence request."

        self.spend_read()
        values = {}
        projection = [header.index(column) for column in columns]
        with self.table.open_rows() as rows:
            matches = (row for row in rows if all(row[i].casefold() in choices for i, choices in predicates.items()))
            if latest_common:
                matches = self.latest_common_rows(matches, homes)
            for row in matches:
                values[tuple(row[i] for i in projection)] = None
                if len(values) > limit:
                    break
        truncated = len(values) > limit
        rows = [dict(zip(columns, v)) for v in list(values)[:limit]]
        no_match = (
            "No matching rows share a fiscal year for every requested home." if latest_common else
            "No matching rows. Check the published names using catalog, or change the filters."
        ) if not rows else None
        description = encoded({"source": self.table.filename, "filters": filters, "columns": columns,
                               "distinct_rows": rows, "more_rows": truncated,
                               "unavailable_columns": missing_columns, "note": no_match})
        lines = [" | ".join(columns)]
        lines.extend(" | ".join(row[c] for c in columns) for row in rows)
        if missing_columns:
            lines.append("Columns unavailable in this workbook: " + ", ".join(missing_columns))
        if no_match:
            lines.append(no_match)
        if truncated:
            lines.append(f"Showing the first {limit} distinct results. More matches are available.")
        selection = ", ".join(f"{name} = {' or '.join(choices)}" for name, choices in filters.items())
        lines.append(f"Source: {self.table.filename}" + (f" ({selection})" if selection else ""))
        self.row_searches[signature] = f"E{len(self.findings) + 1}"
        return self.remember(Finding(description, rows=rows, truncated=truncated, display="\n".join(lines), filters=filters))

    def post(self, message: str) -> str:
        """Share a finding, plan, or specific unresolved question and yield to the scheduler."""
        self.yielded = True
        return message

    def set_intent(self, goal: str, deliverables: list[str] | None = None, places: list[str] | None = None,
                   indicators: list[str] | None = None, years: list[int] | None = None,
                   needs_observations: bool = True, all_indicators: bool = False,
                   time_scope: TimeScope = "unspecified", peer_comparison: bool = False,
                   peer_scope: PeerScope | None = None, criteria: str = "") -> str:
        """Optionally record or revise a free-form goal and criteria describing what a good answer needs.
        Only goal is required. Deliverables default to answer. Include chart or table if requested."""
        if not goal.strip() or any(not 1000 <= year <= 9998 for year in years or ()):
            raise ValueError("Give a goal and use fiscal start years for explicit periods.")
        intent = {"goal": goal.strip(), "criteria": criteria.strip(),
                  "deliverables": list(dict.fromkeys(deliverables or ["answer"]))}
        # A region on the board is already a filter, even when the plan lists it as a place.
        regions = {words(p) for p in self.cohort.provinces} if self.cohort else set()
        names = tuple(dict.fromkeys(self.place(name).name for name in places or () if words(name) not in regions))
        metrics = tuple(dict.fromkeys(self.metric(name) for name in indicators or ()))
        # A peer median is defined relative to a target facility. A population has no such target.
        benchmark = bool(names and (peer_comparison or peer_scope))
        scope = None
        if names or metrics or years or all_indicators or time_scope != "unspecified" or not needs_observations:
            scope = EvidenceScope(names, metrics, tuple(dict.fromkeys(years or ())), needs_observations,
                                  all_indicators, time_scope, benchmark, peer_scope if benchmark else None)
        if self.intent != intent or self.scope != scope:
            self.intent, self.scope = intent, scope
            self.draft, self.approved, self.completion_gap = None, None, None
        return encoded(intent)

    def observations(self, finding: Finding):
        """Yield the reporting place, metric and fiscal year actually present in a finding."""
        if finding.query and finding.evidence:
            query = finding.query
            for point in finding.evidence.points:
                yield query.place.name if query.place else None, query.metric, point.year
                if point.other_rate is not None:
                    place = query.other_place or query.place
                    yield place.name if place else None, query.other_metric, point.year
        if finding.report:
            report = finding.report
            for row in report.rows:
                for place, rate in zip(report.request.homes, row.rates):
                    if rate is not None:
                        yield place.name, self.metric(row.title), row.year if row.year is not None else report.request.year
        for row in finding.rows or ():
            fields = {column: values[0] for column, values in (finding.filters or {}).items() if len(values) == 1} | row
            if "Metric value" in fields and fields["Metric value"].strip().casefold() in {
                "", "-", "suppressed", "not available", "not applicable"
            }:
                continue
            title = fields.get("Indicator") or fields.get("metric")
            metric = next((name for name, published in self.table.titles.items() if published == title), title)
            year = fields.get("Time frame") or fields.get("year")
            try:
                period = fiscal_start(year) if year else None
            except ValueError:
                period = None
            yield fields.get("Place or organization") or fields.get("place"), metric, period

    def progress(self):
        """Compare productive state changes, ignoring extra log entries and role handoffs."""
        return (tuple(self.findings), self.intent, self.scope, self.draft, self.graph, self.approved)

    def missing_reference_table(self):
        """Offer the reviewer a common baseline if separate facility requests stall."""
        if (not self.attempted_report or len(self.named_homes) < 2 or not self.shared_years
                or self.source_reads >= self.budget or self.approved or self.answer or self.draft):
            return False
        # Never substitute a different period for an explicitly dated request or follow-up.
        if self.history or self.context or re.search(r"\b(?:19|20)\d{2}\b", self.question) or (self.scope and self.scope.years):
            return False
        return not any(f.report and set(self.named_homes) <= set(f.report.request.homes)
                       for f in self.findings.values())

    def needs_review(self, previous_ids, reviewed_ids, idle_turns):
        ids = tuple(self.findings)
        if not self.require_review or self.approved or self.answer or self.draft or ids == reviewed_ids:
            return False
        if not self.has_observations():
            return False
        if self.repeated_source or idle_turns >= 2:
            return True
        # An extra lookup can expand a calculation into pages of raw observations.
        # Ask Evaluation what is still missing before making further requests.
        return ids != previous_ids and any(self.findings[ref].summary for ref in previous_ids)

    def has_observations(self):
        return any(next(self.observations(f), None) is not None for f in self.findings.values())

    def check_evidence(self, references: list[str]) -> None:
        # Check coverage using the stored evidence. Evaluation reviews the proposed wording separately.
        findings = [self.findings[ref] for ref in references]
        if self.require_review and self.view and not self.view_ref:
            raise ValueError("Use indicator_series for the requested_rate_table before finishing. "
                             "The table preserves the reader's selected facilities, measures and fiscal years.")
        if self.view_ref and self.view_ref not in references:
            raise ValueError(f"Cite {self.view_ref} for the requested homes, measures and reporting periods.")
        if self.view_ref and references == [self.view_ref]:
            # The rectangular report includes explicit missing entries. It can still be
            # delivered as partial when one of the requested homes has no reported rate.
            return
        if any(f.data and f.data.get("correlation_test") for f in findings):
            return
        if self.correlation_pair and self.significance_requested:
            raise ValueError("A coefficient alone cannot verify significance. Use test_correlation with "
                             f"metrics={list(self.correlation_pair)} and cite the returned evidence.")
        if self.population_peers and self.significance_requested and not any(f.analysis for f in findings):
            raise ValueError("A population peer question needs comparisons across sites. Use lookup_peer_comparison "
                             "with the topic indicators and omit place for all reporters.")
        if len(findings) == 1 and findings[0].analysis and not self.scope:
            # The comparison has already verified every referenced site and year.
            return
        observed = {item for finding in findings for item in self.observations(finding)}
        intent = self.scope
        if all(f.rows == [] for f in findings):
            raise ValueError("Empty results cannot verify a conclusion. Revise the query or report the gap.")
        if self.significance_requested and all(f.data and "matching_places" in f.data for f in findings):
            raise ValueError("The catalog only describes the source. Cite comparison data or state the missing evidence.")
        if intent and intent.needs_observations and not observed:
            raise ValueError("The goal needs reported observations. Retrieve the requested data or explain the source gap.")
        # An aggregate can project away every grouping key. Evaluation checks the SQL,
        # source and answer together instead of requiring raw columns in the result.
        if all(f.data and "sql" in f.data for f in findings):
            return
        if not observed or (intent and not intent.needs_observations):
            if intent and intent.indicators and any(f.definitions for f in findings):
                missing = set(intent.indicators) - {name for f in findings for name in f.definitions}
                if missing:
                    raise ValueError(f"Retrieve definitions for {', '.join(sorted(missing))} before finishing.")
            return
        peer_provinces = {place.province for f in findings if f.report and f.report.peer_comparison
                          for place in f.report.request.homes}
        places = (intent.places if intent and intent.places else
                  tuple(place.name for place in self.named_places
                        if place.level != "Province/territory" or place.name not in peer_provinces))
        indicators = intent.indicators if intent else ()
        years = intent.years if intent else ()
        if intent and intent.peer_comparison and not any(f.report and f.report.peer_comparison and f.report.rows for f in findings):
            raise ValueError("The evidence lacks a peer cohort. Retrieve peer rates and reporting counts for the requested scope.")
        if intent and intent.peer_scope and not any(f.report and f.report.peer_scope == intent.peer_scope for f in findings):
            raise ValueError(f"Retrieve peer rates for the requested cohort ({intent.peer_scope}).")
        if intent and intent.all_indicators:
            available = {metric for place, series in self.table.locations.items() if place.name in places
                         for metric, history in series.items() if history}
            if intent.peer_comparison:
                shown = {self.metric(row.title) for f in findings if f.report and f.report.peer_comparison for row in f.report.rows}
            else:
                shown = {metric for _, metric, _ in observed}
            missing_indicators = available - shown
            if missing_indicators:
                raise ValueError("The overall assessment is missing these indicators: " + ", ".join(sorted(missing_indicators)) + ".")
        if intent and intent.time_scope == "same_period" and len(places) > 1:
            covered_years = [{year for name, _, year in observed if name == place and year is not None} for place in places]
            if not set.intersection(*covered_years):
                raise ValueError("Use a shared fiscal year for comparing the selected places.")
        if intent and intent.time_scope == "trend":
            for place in places or (None,):
                annual = defaultdict(set)
                for p, metric, year in observed:
                    if p == place and year is not None:
                        annual[metric].add(year)
                if not any(len(periods) >= 3 for periods in annual.values()):
                    raise ValueError("A trend needs at least three reported annual observations. Retrieve the intervening years or explain the gap.")
                for p, series in self.table.locations.items():
                    if p.name != place:
                        continue
                    for metric in indicators or tuple(annual):
                        if len(series.get(metric, {})) >= 3 and len(annual[metric]) < 3:
                            raise ValueError(f"Retrieve the annual series for {metric} at {place} before summarizing its direction.")
        if any(p for p, _, _ in observed) and HOME_REFERENCE.search(self.resolved_question) and not places:
            raise ValueError("Identify the home before presenting its rates. Definitions can explain the indicator in the meantime.")
        missing = []
        for place in places or (None,):
            for metric in indicators or (None,):
                for year in years or (None,):
                    if not any((place is None or place == p) and (metric is None or metric == m) and (year is None or year == y)
                               for p, m, y in observed):
                        missing.append(" / ".join(str(value) for value in (place, metric, year) if value is not None))
        if missing:
            raise ValueError("The cited evidence is missing required coverage for " + ", ".join(missing[:8]) + ".")

    def checked_wording(self, answer: str, references: list[str]) -> str:
        """Keep the selection of evidence model-driven. Compute peer claims from those rows."""
        findings = [self.findings[ref] for ref in dict.fromkeys(references)]
        tests = [f for f in findings if f.data and f.data.get("correlation_test")]
        if tests:
            # Only locally calculated test results can substantiate a correlation claim.
            return "\n\n".join(f.summary for f in tests)
        if self.view_ref in references:
            report = self.findings[self.view_ref].report
            if not report.peer_comparison or report.time_series:
                return report.summary
            return peer_answer([report])
        peers = [f.report for f in findings if f.report and f.report.peer_comparison]
        if not peers and any(f.data and f.data.get("peer_population") for f in findings):
            return "\n\n".join(f.summary for f in findings if f.summary)
        if peers:
            parts = [peer_answer(peers)]
            for finding in findings:
                if finding.report and not finding.report.peer_comparison:
                    parts.append(finding.report.summary)
                elif finding.summary:
                    parts.append(finding.summary)
            return "\n\n".join(parts)

        # A descriptive population median can include the home. It is not a verified
        # leave-one-out peer comparison, even when both figures happen to be equal.
        if (re.search(r"\bpeer medians?\b", answer, re.I)
                and re.search(r"%|\b(?:higher|lower|above|below|better|worse|favorable|equal)\b", answer, re.I)):
            raise ValueError("Cite lookup_peer_comparison for each home and measure before comparing to its peer median.")

        # Peer tests above use the tool's verified wording. Other inferences need
        # a matching published benchmark. Rates, rankings and intervals alone cannot verify them.
        notes = [f.evidence.benchmark_note for f in findings if f.evidence and f.evidence.benchmark_note]
        for sentence in re.split(r"(?<=[.!?])\s+|[\n;]", answer):
            if any(sentence.strip() in note for note in notes):
                continue
            # Remove expressions of uncertainty only where they qualify the statistical
            # language. A separate disclaimer cannot cancel a positive claim.
            remainder = re.sub(
                r"\b(?:statistical )?significance (?:cannot|can't|is unknown|is unclear|is undetermined|"
                r"is not (?:established|available)|was not (?:assessed|tested)|has not been established)\b"
                r"|\b(?:cannot|can't|does not|do not|unable to) (?:infer|establish|verify|determine|show|assess) "
                r"(?:statistical )?significance\b",
                "", sentence, flags=re.I)
            if not re.search(r"\bsignifican(?:t|tly|ce)\b|\bstatistically\b|\bp(?:[- ]value)?\s*[<=>≤≥]", remainder, re.I):
                continue
            raise ValueError("The cited data do not verify a statistical test. Describe the reported difference "
                             "and state that statistical significance cannot be established, or quote the exact "
                             "CIHI interpretation for the matching national benchmark.")
        return answer.strip()

    def endorse(self, answer: str, references: list[str]) -> str:
        """Approve a conclusion and its supporting evidence IDs. The application renders peer results
        from the cited home reports, so include every relevant report and only relevant measures."""
        if not answer.strip() or not references or any(ref not in self.findings for ref in references):
            raise ValueError("Endorse a conclusion with existing evidence IDs.")
        self.check_evidence(references)
        answer = self.checked_wording(answer, references)
        self.approved = (answer, list(dict.fromkeys(references)))
        self.draft, self.completion_gap = None, None
        self.yielded = True
        return f"Approved {references}. {answer}"

    def draw_graph(self, reference: str, chart_type: ChartType, x_column: str = "", y_column: str = "") -> str:
        """Draw one graph of a retrieved series or a complete set of numeric source rows. For rows, name the two columns.
        Use a line for a time course, scatter for paired numeric variables, bars for categories, a dot grid for one percentage."""
        if reference not in self.findings:
            raise ValueError("Choose an existing evidence ID to draw.")
        if text_only(self.question):
            raise ValueError("The reader asked for text only.")
        finding = self.findings[reference]
        if finding.analysis:
            graph, _ = make_artifacts(self.directory, finding.analysis)
            self.graph = (reference, graph)
            return graph.filename
        if finding.query:
            path = save_graph(self.directory, finding.query, finding.evidence, chart_type)
        elif finding.report and finding.report.rows:
            if finding.report.time_series:
                if chart_type != "line":
                    raise ValueError("Use a line chart for the indicator time series.")
                path = save_indicator_series(self.directory, finding.report)
            else:
                if chart_type != "bars":
                    raise ValueError("Use bars to chart same-period indicators.")
                path = save_home_graph(self.directory, finding.report)
        elif finding.rows and not finding.truncated:
            path = save_record_graph(self.directory, finding.rows, x_column, y_column, chart_type, finding.text,
                                     self.table.filename)
        else:
            raise ValueError("A chart needs a numeric series or a complete, filtered set of numeric rows.")
        path = path.resolve()
        filename = str(path.relative_to(Path.cwd()) if path.is_relative_to(Path.cwd()) else path)
        self.graph = (reference, Graph(chart_type, filename, "model"))
        return filename

    def publish(self) -> str:
        """Deliver the reviewed answer with its cited evidence and any chart drawn from that evidence."""
        if self.approved is None:
            raise ValueError("Ask Evaluation to review a conclusion with evidence first.")
        answer, refs = self.approved
        graph = self.graph[1] if self.graph and self.graph[0] in refs else None
        visual = "chart" in self.intent["deliverables"] if self.intent else re.search(r"\b(chart|plot|graph)\b", self.question, re.I)
        can_plot = any(f.query or (f.report and f.report.rows) or
                       (f.rows and not f.truncated and len(f.rows[0]) >= 2) for f in (self.findings[r] for r in refs))
        if graph and not Path(graph.filename).is_file():
            raise ValueError("The saved chart is unavailable. Render it again from the cited evidence.")
        if (visual and not text_only(self.question) and not graph and (can_plot or self.intent)
                and self.view_ref not in refs and not any(self.findings[r].analysis for r in refs)):
            raise ValueError("Draw the requested chart from one of the cited evidence IDs before publishing.")
        if self.intent and "table" in self.intent["deliverables"]:
            if not any(f.query or (f.report and f.report.rows) or f.rows for f in (self.findings[r] for r in refs)):
                raise ValueError("Retrieve evidence that can be shown in the requested table before publishing.")
        return self.deliver(answer, refs, graph)

    def deliver(self, answer: str, refs: list[str], graph: Graph | None, status: str = "accepted",
                *, incomplete_review: bool = False) -> str:
        answer = self.checked_wording(answer, refs)
        if any(f.data and f.data.get("correlation_test") and not any(row["p"] for row in f.rows)
               for f in (self.findings[r] for r in refs)):
            status = "partial"
        if incomplete_review:
            answer += "\n\nReview of this result was incomplete."
        cards = None
        analysis = next((self.findings[r].analysis for r in refs if self.findings[r].analysis), None)
        if analysis:
            try:
                graph, cards = make_artifacts(self.directory, analysis, text_only(self.question))
            except (OSError, ImportError, RuntimeError, ValueError) as exc:
                self.record("interaction", "artifact_error", type(exc).__name__)
                answer += "\n\nThe report could not be created. The calculated results are shown here."
                status, graph = "partial", None
            if analysis.unavailable_years or (self.significance_requested and not any(p.p is not None for p in analysis.profiles)):
                status = "partial"
        elif self.significance_requested and any(self.findings[r].report and self.findings[r].report.peer_comparison
                                                  for r in refs):
            status = "partial"
        if status != "accepted" and any(self.findings[r].report and self.findings[r].report.peer_comparison for r in refs):
            answer += "\n\nOnly the cited peer comparisons could be verified. The full request remains unresolved."
        evidence = "\n".join(self.findings[r].display or self.findings[r].text for r in refs)
        reports = [self.findings[r].report for r in refs if self.findings[r].report]
        if self.view_ref in refs or (len(reports) == 1 and len(refs) == 1):
            report = self.findings[self.view_ref].report if self.view_ref in refs else reports[0]
            if self.view_ref in refs and not graph and not text_only(self.question):
                try:
                    if report.time_series:
                        path = save_indicator_series(self.directory, report)
                        graph = Graph("line", str(path.resolve()), "local")
                    elif re.search(r"\b(chart|graph|plot)\b", self.question, re.I):
                        path = save_home_graph(self.directory, report)
                        graph = Graph("bars", str(path.resolve()), "local")
                except (OSError, ImportError, RuntimeError, ValueError) as exc:
                    self.record("interaction", "artifact_error", type(exc).__name__)
                    answer += "\n\nThe chart could not be created. The rates are in the evidence table."
                    status = "partial"
            if self.view_ref in refs and any(None in row.rates for row in report.rows):
                status = "partial"
            self.route = "indicator_series" if report.time_series else "lookup_peer_comparison" if report.peer_comparison else "indicator_table"
            self.add_post(Post(author="query", tool=self.route, content=report))
        if self.view_ref not in refs and any(self.findings[r].data and self.findings[r].rows for r in refs):
            self.route = "analysis"
        self.answer = Answer(status, f"{answer}\n\nSupporting evidence\n{evidence}" if evidence else answer, graph, cards)
        self.yielded = True
        return "Published the answer."

    def finish(self, answer: str, references: list[str]) -> str:
        """Submit a supported draft for Evaluation against the original request.
        Cite existing evidence IDs. Draw a requested chart from a cited finding or have Interaction create it."""
        if self.intent or self.require_review:
            if not answer.strip() or not references or any(ref not in self.findings for ref in references):
                raise ValueError("Give a conclusion and existing evidence IDs.")
            self.check_evidence(references)
            self.draft = (self.checked_wording(answer, references), list(dict.fromkeys(references)))
            self.approved, self.completion_gap = None, None
            return "Evidence coverage verified. Submitted the draft for Evaluation."
        self.endorse(answer, references)
        return self.publish()

    def report_gap(self, answer: str, gap: str, references: list[str]) -> str:
        """Deliver useful partial findings after investigating a source or artifact gap. Describe exactly what remains unresolved."""
        if not gap.strip() or not self.findings or any(ref not in self.findings for ref in references):
            raise ValueError("Investigate the gap first, state it clearly, and cite only existing evidence IDs.")
        if self.correlation_pair and self.significance_requested and self.source_reads < self.budget:
            self.check_evidence(references)
        if self.population_peers and self.significance_requested and self.source_reads < self.budget:
            if not any(self.findings[r].analysis for r in references):
                raise ValueError("Before reporting a gap, use lookup_peer_comparison without place for a statistical "
                                 "screen across reporting homes, then cite its evidence ID.")
        text = "\n\n".join(part for part in (answer.strip(), gap.strip()) if part)
        graph = self.graph[1] if self.graph and self.graph[0] in references else None
        return self.deliver(text, list(dict.fromkeys(references)), graph, "partial" if answer.strip() and references else "insufficient")

    def clarify(self, question: str) -> str:
        """Ask for a specific detail necessary to proceed. If part is already answerable, endorse and publish that part with the follow-up."""
        if not question.strip():
            raise ValueError("Ask for the specific missing detail.")
        self.answer = Answer("clarify", self.checked_wording(question, []))
        self.yielded = True
        return "Requested clarification."

    def topic_indicators(self):
        """Preserve specific phrases. A short topic may cover multiple published measures."""
        text = self.resolved_question
        matches = set()
        for mention in self.metric_search.mentions(text):
            if mention.approximate:
                continue
            matches.update(mention.candidates)
            term = words(text[mention.start:mention.end])
            matches.update(m for m in self.table.titles if f" {term} " in f" {words(m)} ")
        return tuple(m for m in self.table.titles if m in matches)

    def lookup_peer_comparison(self, place: str | None = None, metrics: list[str] | None = None,
                               year: int | None = None, scope: PeerScope = "province",
                               outcome: Literal["worse", "better", "all"] = "all",
                               start: int | None = None, end: int | None = None,
                               provinces: list[str] | None = None) -> str:
        """Analyze which homes stand out vs peers. Omit place for a population, omit dates for
        full history, use outcome=worse or better. Includes annual gaps, statistical screening
        of persistence, a chart and a searchable report. Peers default to the same province.
        Optional provinces restrict the target sites by full province or territory name.
        For one named home supply place for a single year. For named head-to-head use indicator_table."""
        misplaced = self.metric_aliases.get(words(place)) if place and words(place) not in self.table.places.aliases else None
        if misplaced:
            if self.named_homes or self.ambiguities or ((self.context or self.history) and not self.population_peers):
                raise ValueError(f"{place!r} is an indicator. Put it in metrics. Use a facility for place or omit place for all homes.")
            metrics = [misplaced, *(metrics or [])]
            place = None
        if place is not None:
            if provinces:
                raise ValueError("For a named facility use place alone. The provinces filter selects groups of homes.")
            if start is not None or end is not None:
                raise ValueError("Use indicator_series with peer_scope for one facility over time.")
            names = tuple(dict.fromkeys(self.metric(m) for m in metrics)) if metrics else tuple(self.table.titles)
            return self.facility_report((self.facility(place),), names, year, scope)
        if self.named_homes or HOME_REFERENCE.search(self.resolved_question):
            raise ValueError("Specify the target facility in place. Use indicator_table for a direct comparison.")

        topic = self.topic_indicators()
        names = tuple(dict.fromkeys(self.metric(m) for m in metrics)) if metrics else topic or tuple(self.table.titles)
        if topic and (misplaced or set(names) <= set(topic) or (self.population_peers and set(names) == set(self.table.titles))):
            names = topic
        if outcome == "all":
            outcome = "better" if re.search(r"\b(better|best|outperform\w*)\b", self.question, re.I) else "worse"
        regions = tuple(sorted(set(provinces or [p for p in PROVINCES if words(p) in words(self.question)])))
        years = reporting_years(self.table, names, self.resolved_question, year, start, end)
        key = (frozenset(names), years, scope, outcome, regions)
        if key in self.report_searches:
            self.repeated_source, self.yielded = "lookup_peer_comparison", True
            return f"This request already returned {self.report_searches[key]}. Cite its results."
        self.spend_read()
        analysis = analyze_peers(self.table, names, years, scope, outcome, regions)
        result = analysis.brief()
        if misplaced:
            result["correction"] = f"Moved {misplaced!r} from place to metrics. Compared all reporting homes."
        self.report_searches[key] = f"E{len(self.findings)+1}"
        return self.remember(Finding(encoded(result), rows=analysis.rows, data=result, summary=analysis.summary,
                                     display=analysis.evidence, analysis=analysis))

    def analyze_rates(self, metrics: list[str] | None = None, places: list[str] | None = None,
                      provinces: list[str] | None = None, year: int | None = None,
                      group_by: Grouping = "place", statistic: Statistic = "mean", order: Order = "ascending",
                      limit: int = 10, minimum: float | None = None, maximum: float | None = None) -> str:
        """Rank or summarize all reporting facilities, including unnamed homes. Omit metrics for all
        indicators ranked separately, year for latest shared period. Filter by full province names,
        places or inclusive percentage bounds. Group by place, province or all. Statistics are unweighted.
        Use favorable for best outcomes, ascending for lowest, descending for highest. Limit applies
        after sorting (1–100 per indicator). overlap identifies shared first ranks across all measures
        before display limits. Missing rates excluded. Check cutoff ties before claiming winners."""
        names = list(self.table.titles) if metrics is None else list(dict.fromkeys(self.metric(m) for m in metrics))
        homes = {home for home in self.table.locations if home.level == "Facility"}
        if places is not None:
            homes &= {self.facility(name) for name in places}
        if provinces is not None:
            requested = {p.strip().casefold() for p in provinces}
            available = {home.province.casefold() for home in homes}
            if requested - available:
                raise ValueError(f"Choose provinces in the selected cohort: {sorted(available)}.")
            homes = {home for home in homes if home.province.casefold() in requested}
        self.spend_read()
        period, rows, coverage, overlap = summarize_rates(self.table.locations, homes, names, year, group_by,
                                                statistic, order, limit, minimum, maximum)
        filters = {"places": places, "provinces": provinces, "year": period, "minimum": minimum, "maximum": maximum}
        note = "Unweighted facility statistics. Missing rates excluded. Ranks are per indicator, with equal values tied."
        result = {"source": self.table.filename, "filters": filters, "group_by": group_by, "statistic": statistic,
                  "coverage": coverage, "rows": rows, "note": note, "overlap": overlap}
        leaders = overlap["first_on_every_measure"]
        unit = "" if statistic == "count" else "%"
        measures = ", ".join(f"{name} ({'lowest' if item['order'] == 'ascending' else 'highest'} {item['first_value']}{unit})"
                             for name, item in coverage.items() if item["reported"] and item["groups"])
        population = {"place": "homes", "province": "provinces", "all": "groups"}[group_by]
        period_text = f"{period}–{period+1}"
        if group_by == "all":
            summary = f"Selected facilities in {period_text}, {statistic} by indicator: " + ", ".join(
                f"{m} {c['first_value']}{unit}" for m, c in coverage.items() if c["groups"])
        elif any(not item["groups"] for item in coverage.values()):
            summary = f"Some measures have no matching data in {period_text}. No joint ranking is available."
        else:
            summary = (f"In {period_text}, {len(leaders)} of {overlap['groups_with_all_measures']:,} "
                       f"{population} with complete data ranked first across the selected measures "
                       f"using the {statistic} for {measures}.")
            if leaders:
                summary += " " + ", ".join(leaders[:limit]) + ("." if len(leaders) <= limit else " (additional ties omitted).")
        lines = [summary, " | ".join(rows[0]), *(" | ".join(row.values()) for row in rows), note]
        for metric, counts in coverage.items():
            lines.append(f"{metric}: {counts['reported']} reported, {counts['missing']} missing, "
                         f"{counts['included']} included. Showing {counts['shown']} of {counts['groups']} groups "
                         f"({counts['order']}). Additional ties at cutoff: {counts['additional_ties_at_cutoff']}.")
        lines.append(f"Source: {self.table.filename}. Filters: {encoded(filters)}")
        return self.remember(Finding(encoded(result), rows=rows, display="\n".join(lines), data=result, summary=summary))

    def test_correlation(self, metrics: list[str]) -> str:
        """Test linear association between two distinct facility indicators in the selected cohort.
        Supply both indexed metric names. Matches homes within each fiscal year and returns n,
        Pearson r, two-sided permutation p and Holm-adjusted p. Use for significance instead of pooled SQL."""
        pair = tuple(dict.fromkeys(self.metric(m) for m in metrics))
        if not self.cohort or len(pair) != 2:
            raise ValueError("Select a geographic cohort and exactly two distinct metrics.")
        if self.correlation_pair and set(pair) != set(self.correlation_pair):
            raise ValueError(f"Use the requested indicators {self.correlation_pair}.")
        self.spend_read()
        rows, summary = annual_association(self.table, pair, self.cohort)
        data = {"source": self.table.filename, "correlation_test": True, "metrics": pair,
                "cohort": asdict(self.cohort), "rows": rows, "summary": summary, "filters": {}}
        display = "\n".join([" | ".join(rows[0]), *(" | ".join(row.values()) for row in rows),
                              f"Source: {self.table.filename}"])
        return self.remember(Finding(encoded(data), rows=rows, data=data, summary=summary, display=display))

    def run_sql(self, sql: str, limit: int = 30) -> str:
        """Compute over full data with one read-only SQLite SELECT or WITH. Joins, INTERSECT,
        grouping and window functions are available. rates(place, province, metric, year, rate, direction)
        contains reported facility percentages, indexed_indicators names and integer fiscal start years.
        See sql_tables for exact columns. direction is text. Both rates and cohort have favorable_rate
        (negative rate for Lower, positive for Higher). Read existing tables directly. For changes over
        the selected window use cohort_trends.annual_change or slope(favorable_rate,year) per place and metric.
        corr(x,y) gives descriptive Pearson r only. Use test_correlation for a formal association test.
        worksheet contains the original board columns as text. Quote column names with double quotes.
        Keep nulls distinct from zero. Use unique aliases. Display limit 1–100 applies after computation."""
        self.spend_read()
        sources = set()
        rows, truncated = self.database.query(sql, limit, sources=sources)
        if not rows:
            raise ValueError("No rows matched. Check metric names, period and conditions before retrying.")
        result = {"source": self.table.filename, "filters": {}, "sql": sql, "rows": rows, "more_rows": truncated}
        lines = [" | ".join(rows[0]), *(" | ".join(row.values()) for row in rows)]
        if sources & {"cohort", "cohort_trends"}:
            result["cohort"] = asdict(self.cohort)
            lines.append("Calculation: " + sql)
        if truncated:
            lines.append("Additional rows omitted. Aggregate before drawing conclusions about the full result.")
        lines.append(f"Source: {self.table.filename}")
        return self.remember(Finding(encoded(result), rows=rows, truncated=truncated,
                                     display="\n".join(lines), data=result))

    def source_methods(self):
        sources = (self.catalog, self.lookup_rates, self.read_rows, self.lookup_definitions)
        if any(place.level == "Facility" for place in self.table.locations):
            sources += (self.indicator_table, self.indicator_series, self.lookup_peer_comparison, self.analyze_rates)
            if self.table.workbook_rows is not None:
                sources += (self.run_sql,)
                if self.cohort:
                    sources += (self.test_correlation,)
        return sources

    def tools(self, role: Role | Literal["coordinator"]):
        sources = self.source_methods()
        actions = {"interaction": (self.post, self.draw_graph, self.publish, self.clarify),
                   "query": (*sources, self.post),
                   "analysis": (*sources, self.post),
                   "evaluation": (self.post, self.endorse),
                   "coordinator": (*sources, self.set_intent, self.draw_graph, self.finish,
                                   self.publish, self.report_gap, self.clarify)}
        methods = actions[role]
        if self.cohort:
            # Keep the general computation tools. A region cannot fill a facility argument.
            excluded = {"indicator_table", "indicator_series", "lookup_rates", "lookup_peer_comparison", "analyze_rates"}
            methods = [method for method in methods if method.__name__ not in excluded]
        return {f.__name__: FunctionTool(f, f.__doc__.strip()) for f in methods}

    async def execute(self, call: FunctionCall, tools, token) -> tuple[str, bool]:
        """Validate and execute one action, sharing lookup results and failed arguments across roles."""
        key = None
        self.repeated_source = None
        previous_failure, self.last_failure = self.last_failure, None
        try:
            if previous_failure and previous_failure[:2] == (call.name, call.arguments):
                self.repeated_source, self.yielded = call.name, True
                self.last_failure = previous_failure
                return f"These arguments already failed. Change the request. {previous_failure[2]}", True
            tool = tools.get(call.name)
            if tool is None:
                if self.cohort and call.name in RATE_LOOKUPS | {"analyze_rates"} and "run_sql" in tools:
                    raise ValueError("The region selects a group of homes. Use run_sql with FROM cohort "
                                     "to calculate across the selected facilities and years.")
                raise ValueError(f"{call.name!r} is unavailable. Available tools: {', '.join(tools)}.")
            args = tool_arguments(tool, call.arguments)
            # A rate question constrains the data independently of which lookup tool
            # the agent picked. Leave custom calculations and raw metadata requests intact.
            use_view = self.require_review and self.select_rate_view(call.name, args)
            if (not self.view and call.name in RATE_LOOKUPS | {"analyze_rates"}
                    and not self.has_observations()
                    and self.finish_if_unavailable(rate_lookup=True)):
                return self.answer.text, False
            # Resolve standalone peer requests from the reader's dates, including
            # explicit snapshots. A follow-up may inherit its dates from context.
            if (call.name == "lookup_peer_comparison" and self.population_peers
                    and not self.history and not self.context and not self.has_observations()):
                for field in ("year", "start", "end"):
                    args.pop(field, None)
            # Share previous lookup results and errors across roles for this question.
            if any(method.__name__ == call.name for method in self.source_methods()):
                key = ("indicator_series", "requested_rate_table") if use_view else (
                    call.name, json.dumps(args, sort_keys=True, ensure_ascii=False))
                if key in self.source_actions:
                    self.repeated_source, self.yielded = call.name, True
                    previous, failed = self.source_actions[key]
                    if failed:
                        self.last_failure = (call.name, call.arguments, previous)
                        return f"These arguments already failed. Change the request. {previous}", True
                    reference = previous.partition("]")[0].removeprefix("[")
                    return f"This request already returned {reference}. Reuse the existing evidence or change the request.", False
            if use_view:
                result = await asyncio.to_thread(self.read_view), False
            else:
                result = str(await tool.run_json(args, cancellation_token=token)), False
        except (OSError, ImportError, RuntimeError) as exc:
            if call.name != "draw_graph":
                raise
            result = "Chart unavailable. Finish with the verified results and explain the missing chart.", True
            self.record("interaction", "artifact_error", type(exc).__name__)
        except (TypeError, ValueError, OverflowError, RecursionError) as exc:
            result = str(exc), True
            # A role mismatch is temporary. Never block another role from using its own tool.
            if call.name in tools:
                self.last_failure = (call.name, call.arguments, str(exc))
            if call.name in {"finish", "endorse", "publish"}:
                self.completion_gap = result[0]
        if key is not None and self.repeated_source is None:
            self.source_actions[key] = result
        return result


class Collaborator(RoutedAgent):
    def __init__(self, role: Role, client: ChatCompletionClient, work: Workspace):
        super().__init__(ROLES[role])
        self.role, self.client, self.work = role, client, work
        self.actions = work.tools(role)
        self.blinded_review = role == "evaluation" and getattr(work, "review_mode", "standard") in {"evidence_only", "consolidated"}
        if self.blinded_review:
            self.actions = review_tools(work, self.actions)

    @message_handler
    async def act(self, message: Assignment, ctx: MessageContext) -> None:
        work = self.work
        instruction = getattr(work, "shared_prompt", SHARED) + "\n\n" + getattr(work, "role_prompts", ROLES)[self.role]
        if getattr(work, "review_mode", "standard") == "consolidated":
            instruction += "\n\n" + TOOL_POLICY
        if self.blinded_review:
            instruction += "\n\n" + REVIEW_INSTRUCTION
            visible_state, assignment = evidence_review_state(work), REVIEW_ASSIGNMENT
        else:
            visible_state = compact_state(work) if getattr(work, "review_mode", "standard") == "consolidated" else work.state()
            assignment = message.task
        messages = [SystemMessage(content=instruction),
                    UserMessage(content=visible_state + "\nCurrent assignment: " + assignment, source="coordinator")]
        work.yielded = False
        work.repeated_source = None
        consecutive_errors = format_errors = 0
        # A specialist can take several steps before returning control to the coordinator.
        for _ in range(6):
            calls = await work.request_action(self.role, self.client, messages, list(self.actions.values()), ctx.cancellation_token)
            if isinstance(calls, str):
                work.record(self.role, "post", calls)
                return
            if not calls:
                feedback = work.action_feedback()
                work.record(self.role, "action_error", feedback)
                format_errors += 1
                if format_errors >= 2:
                    return
                messages.append(UserMessage(content=feedback, source="repair"))
                continue
            format_errors = 0
            messages.append(AssistantMessage(content=calls, source=self.role))
            results = []
            for call in calls:
                if work.yielded:
                    break
                output, error = await work.execute(call, self.actions, ctx.cancellation_token)
                work.record(self.role, call.name, output)
                consecutive_errors = consecutive_errors + 1 if error else 0
                if consecutive_errors >= 2:
                    return
                results.append(FunctionExecutionResult(name=call.name, call_id=call.id, content=work.model_result(output), is_error=error))
            if work.yielded:
                return
            messages.append(FunctionExecutionResultMessage(content=results))


async def collaborate(question: str, table: RateTable, client: ChatCompletionClient, directory: Path, budget: int,
                      history: tuple[dict, ...] = (), context: dict[str, str] | None = None,
                      provider: str | None = None, trace: Trace | None = None,
                      cancellation_token: CancellationToken | None = None, *, workspace: Workspace | None = None,
                      review_mode: str = "standard") -> Board:
    cancellation_token = cancellation_token or CancellationToken()
    if review_mode not in {"standard", "evidence_only", "consolidated"}:
        raise ValueError("Unknown review mode")
    work = workspace if workspace is not None else Workspace(question, table, directory, budget, history, context, provider, trace)
    work.review_mode = review_mode
    if review_mode == "consolidated":
        work.model_request_cap = getattr(work, "max_requests", min(24, 2 * budget + 6))
    if result := work.coverage_board():
        return result
    runtime = SingleThreadedAgentRuntime()
    for role in ROLES:
        await Collaborator.register(runtime, role, lambda role=role: Collaborator(role, client, work))

    def assign(role: Role, task: str) -> Assignment:
        if not task.strip():
            raise ValueError("Give the contributor a concrete question or objective.")
        return Assignment(role, task)

    selector = FunctionTool(assign, "Select the next contributor and a task based on the current public board.")

    def reply(message: str) -> None:
        if not message.strip() or work.intent or work.findings or re.search(r"\d|%", message):
            raise ValueError("Use finish or report_gap for evidence-backed conclusions.")
        work.answer = Answer("accepted", work.checked_wording(message, []))
        work.record("coordinator", "reply", "Delivered a conversational response.")

    social = FunctionTool(reply, "Reply directly to a greeting, thanks, or a question about dashboard capabilities.")
    actions = {"assign": selector, "reply": social, **work.tools("coordinator")}
    runtime.start()
    invalid_actions = format_errors = 0
    repeated_turns = 0
    recovered_stall = False
    review_failed = False
    last_review = ()
    active_role = "coordinator"

    async def delegate(role: Role, task: str) -> None:
        nonlocal active_role
        active_role = role
        work.record("coordinator", "assign", f"{role}: {task}")
        await runtime.send_message(Assignment(role, task), AgentId(role, "session"), cancellation_token=cancellation_token)

    async def recover_stall() -> bool:
        nonlocal recovered_stall, repeated_turns, invalid_actions, format_errors
        # Planning is optional. A catalog-only run still has the original request to investigate.
        discovery_only = work.require_review and work.findings and not work.has_observations()
        can_recover = work.intent or work.named_places or work.cohort or discovery_only
        if getattr(work, "review_mode", "standard") == "consolidated":
            can_recover = can_recover or bool(work.source_methods())
        if recovered_stall or not can_recover:
            return False
        recovered_stall = True
        if work.approved:
            role: Role = "interaction"
        elif work.has_observations() or work.cohort:
            role = "analysis"
        else:
            role = "query"
        goal = work.intent["goal"] if work.intent else work.resolved_question
        last_issue = work.last_failure[2] if work.last_failure else None
        if work.correlation_pair and work.significance_requested:
            goal += f" Use test_correlation with metrics={list(work.correlation_pair)} and post its evidence ID."
        elif work.cohort:
            goal += " Use run_sql with the existing sql_tables. Check the scope, coverage and units, then post the evidence ID."
        task = (f"The previous attempts stalled. Advance the original goal: {goal}\n"
                f"Current gap: {work.completion_gap or last_issue or 'Inspect the board for evidence or deliverables still needed.'}\n"
                "Reuse findings and try a different action for any repeated lookup. Return the usable result or explain the limitation.")
        await delegate(role, task)
        work.repeated_source = None
        repeated_turns = invalid_actions = format_errors = 0
        return True

    try:
        for _ in range(min(24, 2 * budget + 6)):
            active_role = "coordinator"
            before = work.progress()
            # Only identical requests are blocked. Corrected calls still need the same schema.
            instruction = getattr(work, "shared_prompt", SHARED) + "\n\n" + getattr(work, "coordinator_prompt", COORDINATOR)
            consolidated = review_mode == "consolidated"
            if consolidated:
                instruction += "\n\n" + TOOL_POLICY
            messages = [SystemMessage(content=instruction),
                        UserMessage(content=compact_state(work) if consolidated else work.state(), source="board")]
            calls = await work.request_action("coordinator", client, messages, list(actions.values()), cancellation_token)
            try:
                if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], FunctionCall):
                    raise ValueError(work.action_feedback())
                call = calls[0]
                if call.name == "assign":
                    work.last_failure = None
                    assignment = await selector.run_json(tool_arguments(selector, call.arguments), cancellation_token=cancellation_token)
            except (TypeError, ValueError) as exc:
                if isinstance(calls, list) and len(calls) == 1 and isinstance(calls[0], FunctionCall):
                    work.last_failure = (calls[0].name, calls[0].arguments, str(exc))
                work.record("coordinator", "assignment_error", str(exc))
                if work.approved:
                    try:
                        work.record("interaction", "publish", work.publish())
                    except ValueError as pending:
                        work.record("interaction", "publish", str(pending))
                    else:
                        break
                format_errors += 1
                if format_errors >= 2 and not await recover_stall():
                    break
                if work.answer is not None:
                    break
                continue
            format_errors = 0
            work.repeated_source = None
            # Assignments pass control to a specialist. Other tools run on the coordinator's turn.
            if call.name == "assign":
                invalid_actions = 0
                await delegate(assignment.role, assignment.task)
            else:
                result, error = await work.execute(call, actions, cancellation_token)
                if call.name != "reply" or error:
                    work.record("coordinator", call.name, f"Tool error: {result}" if error else result)
                # Give a failed action a correction turn. Repeated requests have their own stall counter.
                invalid_actions = invalid_actions + 1 if error and not work.repeated_source else 0
                if call.name == "set_intent" and work.cohort and not error and not work.findings:
                    await delegate("analysis", "Execute the plan using test_correlation for paired indicators or run_sql for other calculations. Inspect the results, "
                                   "correct errors and post the evidence ID and method.")
                # Submitting a draft starts review. Approval is a separate step before delivery.
                if call.name == "finish" and work.draft and not error:
                    await delegate("evaluation", "Review the draft against the original request and cited evidence. "
                                   "Endorse the corrected wording if supported, or post the specific gap to repair.")
                    if not work.approved:
                        work.completion_gap = "Evaluation did not endorse the draft. Address its feedback and submit a revision."
            if work.answer is not None:
                break
            repeated_turns = repeated_turns + 1 if work.repeated_source or (
                before == work.progress() and not work.last_failure) else 0
            stalled = work.repeated_source or repeated_turns >= 2 or invalid_actions >= 2
            if (stalled and work.require_review and work.last_failure
                    and work.last_failure[0] in RATE_LOOKUPS | {"read_rows"} and work.view and not work.view_ref
                    and work.source_reads < work.budget):
                # A failed model action can be repaired from a fully resolved selection.
                # Give Evaluation the actual data instead of delegating the same failing lookup.
                baseline = await asyncio.to_thread(work.read_view)
                if work.answer:
                    break
                work.record("query", "indicator_series", baseline)
                work.last_failure = None
                invalid_actions = 0
            elif stalled and work.require_review and work.missing_reference_table():
                # Provide evidence for review without deciding whether it answers the request.
                baseline = await asyncio.to_thread(work.facility_report, work.named_homes, tuple(table.titles), None)
                work.record("query", "indicator_table", baseline)
                work.last_failure = None
                invalid_actions = 0
            elif invalid_actions >= 2 and not await recover_stall():
                break
            if active_role != "evaluation" and work.needs_review(before[0], last_review, repeated_turns):
                last_review = tuple(work.findings)
                review_start = len(work.posts)
                await delegate("evaluation", "Check the original request against the available evidence now. "
                               "Synthesize and endorse a direct answer if supported. Otherwise post the exact gap.")
                repeated_turns = 0
                if not work.approved:
                    # If the reviewer exhausted its retries without feedback, preserve a
                    # calculation as partial instead of sending the same lookup around again.
                    feedback = any(p.author == "evaluation" and p.tool == "post" for p in work.posts[review_start:])
                    if not feedback and any(f.summary for f in work.findings.values()):
                        review_failed = True
                        break
                    work.completion_gap = "Address Evaluation's latest feedback before requesting further review."
            # Try to publish the reviewed answer. Interaction can supply a missing deliverable.
            if (work.intent or work.require_review) and work.approved and work.answer is None:
                try:
                    work.record("interaction", "publish", work.publish())
                except ValueError as pending:
                    issue = str(pending)
                    if issue != work.completion_gap:
                        work.completion_gap = issue
                        await delegate("interaction", f"Complete delivery of the reviewed answer. {issue}")
            if work.answer is not None:
                break
            if repeated_turns >= 2 and not await recover_stall():
                break
            if work.answer is not None:
                break
    except ModelBudgetExhausted:
        work.record("coordinator", "model_budget_exhausted", "The shared model-call budget was reached; retain only verified evidence.")
    except asyncio.CancelledError:
        cancellation_token.cancel()
        # Let the cancelled contributor acknowledge its message before closing the queue.
        await runtime.stop_when_idle()
        raise
    except APIError as exc:
        status = getattr(exc, "status_code", None)
        reason = provider_error(provider, exc)
        detail = f"{active_role}, {type(exc).__name__}" + (f", HTTP {status}" if status else "")
        request_id = getattr(exc, "request_id", None)
        if request_id and re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", request_id):
            detail += f", request ID {request_id}"
        # Do not expose request headers, credentials or raw provider bodies to the reader.
        diagnostic = f"{reason} ({detail})"
        work.record(active_role, "model_unavailable", diagnostic)
        if not any(f.report or f.summary or f.rows for f in work.findings.values()):
            work.answer = Answer("insufficient", "Please try this question again in a moment.")
    finally:
        await asyncio.to_thread(work.database.close)
        await runtime.close()
    if work.answer is None:
        if review_failed:
            reason = "evaluation returned neither an approval nor a gap"
        elif repeated_turns >= 2:
            reason = "the agent repeated a source request without advancing the evidence"
        elif invalid_actions >= 2 or format_errors >= 2:
            reason = "the agent could not select a valid action"
        else:
            reason = "the scheduling limit was reached"
        work.record("coordinator", "model_incomplete",
                    f"{work.provider_name} did not complete the workflow: {reason} "
                    f"({work.model_requests} model requests, {work.source_reads} source reads).")
    # Keep usable evidence when scheduling ends before the full answer can be delivered.
    if work.answer is None and work.approved:
        wording, refs = work.approved
        try:
            work.record("interaction", "publish", work.publish())
        except ValueError as pending:
            work.record("interaction", "report_gap", work.deliver(f"{wording}\n\n{pending}", refs, None, "partial"))
    if work.answer is None and (work.intent or work.require_review):
        # Preserve a supported calculation even if the model never produced an approved draft.
        # Reject unrelated reports and keep the result visibly partial.
        candidates = []
        for ref, finding in work.findings.items():
            if not finding.summary and not (finding.report and finding.report.rows) and not finding.rows:
                continue
            try:
                work.check_evidence([ref])
            except ValueError:
                continue
            candidates.append((ref, finding))
        if candidates:
            ref, finding = max(candidates, key=lambda item: (bool(item[1].summary), bool(item[1].report)))
            wording = finding.summary or (finding.report.summary if finding.report else
                       f"The lookup returned {len(finding.rows)} rows shown in Evidence. "
                       "The requested conclusion could not be verified.")
            graph = work.graph[1] if work.graph and work.graph[0] == ref else None
            work.record("interaction", "report_gap", work.deliver(wording, [ref], graph, "partial", incomplete_review=True))
    answer = work.answer or Answer("insufficient", "The agents could not verify a complete answer within this run.")
    work.add_post(Post(author="interaction", content=answer))
    return Board(posts=tuple(work.posts), max_queries=budget, source_reads=work.source_reads, route=work.route,
                 resolved_question=work.resolved_question)
