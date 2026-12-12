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

from .agents import Activity, Answer, Board, Post, Question, Trace
from .charts import ChartType, Graph, chart_rule, save_graph, save_home_graph, save_indicator_series, save_record_graph, text_only
from .cihi import HOME_REFERENCE, Place, words
from .family import DEFINITIONS
from .home_reports import HomeReport, HomeRequest, PeerScope, lookup_home_report, lookup_indicator_series, lookup_peer_report
from .name_search import NameSearch
from .prompts import COORDINATOR, ROLES, SHARED
from .providers import PROVIDERS, provider_error
from .questions import match_metrics, metric_terms
from .trends import Evidence, Query, RateTable, evaluate, fiscal_start, make_query, render


Role = Literal["interaction", "query", "evaluation"]
Deliverable = Literal["answer", "table", "chart"]
TimeScope = Literal["unspecified", "same_period", "trend"]
MODEL_WAIT_REPORT_SECONDS = 30


@dataclass(frozen=True)
class Assignment:
    role: Role
    task: str


@dataclass
class Finding:
    text: str
    query: Query | None = None
    evidence: Evidence | None = None
    rows: list[dict[str, str]] | None = None
    truncated: bool = False
    display: str = ""
    report: HomeReport | None = None
    filters: dict[str, list[str]] | None = None
    definitions: tuple[str, ...] = ()


@dataclass(frozen=True)
class Intent:
    goal: str
    deliverables: tuple[str, ...]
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


class Workspace:
    """All mutable state belongs to one question. Evidence IDs refer to actual tool results."""

    def __init__(self, question: str, table: RateTable, directory: Path, budget: int,
                 history: tuple[dict, ...], context: dict[str, str] | None,
                 provider: str | None, trace: Trace | None = None):
        self.question, self.table, self.directory, self.budget = question, table, directory, budget
        self.posts = [Post(author="user", content=Question(question))]
        self.findings: dict[str, Finding] = {}
        self.row_searches = {}
        self.source_actions: dict[tuple[str, str], tuple[str, bool]] = {}
        self.repeated_source: str | None = None
        self.approved: tuple[str, list[str]] | None = None
        self.draft: tuple[str, list[str]] | None = None
        self.intent: Intent | None = None
        self.completion_gap: str | None = None
        self.graph: tuple[str, Graph] | None = None
        self.answer: Answer | None = None
        self.route: str | None = None
        self.source_reads = 0
        self.yielded = False
        # Configured providers select tools through JSON. Injected clients may use native tools.
        self.text_actions = provider is not None
        self.require_intent = provider is not None
        self.provider_name = PROVIDERS[provider][0] if provider else "Model service"
        self.model_requests = 0
        self.history, self.context = history, context
        self.metric_aliases = metric_terms(tuple(table.titles or table.series))
        self.metric_search = NameSearch({term: (metric,) for term, metric in self.metric_aliases.items()}, min_letters=4)
        self.resolutions, self.ambiguities = self.resolve_mentions(question)
        self.resolved_question = self.apply_resolutions(question, self.resolutions)
        self.named_places = self.match_places(self.resolved_question)
        self.trace = trace
        if trace:
            trace(self.posts[0])

    def add_post(self, post: Post):
        self.posts.append(post)
        if self.trace:
            self.trace(post)

    def record(self, role: str, tool: str, result: str):
        self.add_post(Post(author=role, tool=tool, content=Activity(result=result)))

    async def call_model(self, role: str, client: ChatCompletionClient, messages, **options):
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
        role_instruction, *conversation = messages
        prompt = (
            role_instruction.content + "\n\n"
            'Choose one action. Return only a JSON object of the form {"tool":"tool_name","arguments":{}}. '
            "Copy the exact tool name from the list and use its declared arguments. "
            "Agent roles are values for assign.role.\n"
            + encoded([tool.schema for tool in tools])
        )
        history = encoded([message.model_dump() for message in conversation])
        response = await self.call_model(role, client,
                                         [SystemMessage(content=prompt), UserMessage(content=history, source="board")],
                                         cancellation_token=token,
                                         extra_create_args={"response_format": {"type": "json_object"}})
        if not isinstance(response.content, str):
            return []
        content = response.content.strip()
        fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", content, re.DOTALL | re.IGNORECASE)
        if fenced:
            content = fenced[1]
        try:
            action = json.loads(content)
        except ValueError:
            return response.content
        if not isinstance(action, dict):
            return []
        if set(action) == {"tool", "arguments"} and isinstance(action["tool"], str) and isinstance(action["arguments"], dict):
            return [FunctionCall(id=uuid4().hex, name=action["tool"], arguments=encoded(action["arguments"]))]
        note = action.get("message")
        return note if isinstance(note, str) else []

    def state(self) -> str:
        # Findings are stored once in the public record, including their sources and observations.
        public = [{"by": p.author, "action": p.tool, "result": p.content.result}
                  for p in self.posts if isinstance(p.content, Activity)]
        prior_requests = [
            {name: turn[name] for name in ("question", "resolvedQuestion", "context", "graph") if turn.get(name)}
            for turn in self.history
        ]
        return encoded({"request_recap": {"prior_requests": prior_requests, "selected_card": self.context,
                                          "latest_request": self.question},
                        "question": self.question, "recent_turns": self.history[-4:],
                        "resolved_question": self.resolved_question,
                        "name_corrections": self.resolutions, "ambiguous_names": self.ambiguities,
                        "file": self.table.filename, "columns": self.table.columns,
                        "indexed_indicators": list(self.table.titles or self.table.series),
                        "published_place_matches_in_request": [asdict(place) for place in self.named_places],
                        "public_board": public, "evidence_ids": list(self.findings),
                        "intent": asdict(self.intent) if self.intent else None,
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
        lines = [f"Source: {self.table.filename}", "Columns: " + ", ".join(self.table.columns)]
        if result["indicators"]:
            lines.append("Indicators: " + ", ".join(result["indicators"]))
        if places:
            listed = ", ".join(f"{p.name} ({p.level})" for p in places[:20])
            lines.append(f"Reporting places ({len(places)} matches): {listed}")
        return self.remember(Finding(encoded(result), display="\n".join(lines)))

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

    def lookup_rates(self, metric: str, place: str, kind: str = "trend", start: int | None = None,
                     end: int | None = None, other_metric: str | None = None, other_place: str | None = None) -> str:
        """Read indexed percentages. Give a published place (Canada for national), analysis kind and optional fiscal start years.
        Kinds: trend, proportion, comparison (two series), relationship, variation, net change. Empty place for a simple CSV.
        Compare one indicator across two places with other_place. Omitted years use their overlap or latest single year."""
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
        """Retrieve published facility rates side by side for named homes, using one fiscal year.
        Omit metrics for all available indicators and omit year for the latest shared period.
        Includes favorable directions and available confidence intervals and benchmark labels.
        Use lookup_rates for an annual series. The table can be charted with bars."""
        homes = tuple(self.facility(name) for name in places)
        if not homes or len(set(homes)) != len(homes):
            raise ValueError("Supply one or more distinct facility names.")
        metric_names = tuple(dict.fromkeys(self.metric(metric) for metric in metrics)) if metrics else tuple(self.table.titles)
        self.spend_read()
        return self.remember_report(lookup_home_report(HomeRequest(homes, year, metric_names), self.table))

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

    def remember_report(self, report: HomeReport) -> str:
        result = {"series": report.labels, "year": report.request.year, "source": report.source,
                  "indicators": [asdict(row) for row in report.rows], "summary": report.summary,
                  "notes": report.notes, "limitations": report.limitations, "peer_scope": report.peer_scope}
        if not report.peer_comparison:
            optional_columns = ("Confidence interval lower limit", "Confidence interval upper limit", "Performance comparison")
            result["unavailable_columns"] = [column for column in optional_columns if column not in self.table.columns]
        return self.remember(Finding(encoded(result), display=report.evidence_text(), report=report))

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

    def read_rows(self, filters: dict[str, str | list[str]], columns: list[str],
                  limit: int | None = None, latest_common: bool | None = None) -> str:
        """Search source rows. Use a list of separate values for several homes or indicators. Values within a
        list are alternatives. Use latest_common=true for a single shared fiscal year, or false for all periods.
        Multi-home workbook reads default to the latest shared year when there is no Time frame filter."""
        if not columns or len(set(columns)) != len(columns) or (limit is not None and not 1 <= limit <= 30):
            raise ValueError("Choose distinct column names and a result limit from 1 to 30.")
        header = self.table.columns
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
        limit = limit if limit is not None else (30 if latest_common else 12)
        predicates = {header.index(column): frozenset(value.casefold() for value in choices)
                      for column, choices in filters.items()}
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

    def set_intent(self, goal: str, deliverables: list[Deliverable], places: list[str] | None = None,
                   indicators: list[str] | None = None, years: list[int] | None = None,
                   needs_observations: bool = True, all_indicators: bool = False,
                   time_scope: TimeScope = "unspecified", peer_comparison: bool = False,
                   peer_scope: PeerScope | None = None) -> str:
        """Set the user's intended outcome and the deliverables to verify. Use published places and indicators.
        Include exact fiscal start years only when required. For an overall view use all_indicators=true and omit indicators.
        Use time_scope=trend for a trajectory, same_period for a cross-sectional comparison.
        Use peer_comparison=true for a benchmark against a group of peer facilities. Specify peer_scope when material.
        Set needs_observations=false for definitions, schema, or availability. Revise the intent when new evidence clarifies it."""
        goal = goal.strip()
        if not goal or not deliverables or any(not 1000 <= year <= 9998 for year in years or ()):
            raise ValueError("State an outcome, select deliverables, and use valid fiscal start years if needed.")
        names = tuple(dict.fromkeys(self.place(name).name for name in places)) if places else ()
        metrics = tuple(dict.fromkeys(self.metric(name) for name in indicators)) if indicators else ()
        intent = Intent(goal, tuple(dict.fromkeys(deliverables)), names, metrics,
                        tuple(dict.fromkeys(years or ())), needs_observations, all_indicators, time_scope,
                        peer_comparison or peer_scope is not None, peer_scope)
        if self.intent != intent:
            self.intent, self.draft, self.approved, self.completion_gap = intent, None, None, None
        return encoded(asdict(intent))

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
            yield fields.get("Place or organization"), metric, period

    def check_evidence(self, references: list[str]) -> None:
        # Check coverage using the stored evidence. Evaluation reviews the proposed wording separately.
        findings = [self.findings[ref] for ref in references]
        observed = {item for finding in findings for item in self.observations(finding)}
        intent = self.intent
        if self.require_intent and intent is None:
            raise ValueError("Record the reader's intended outcome and scope with set_intent before final delivery.")
        if intent and intent.needs_observations and not observed:
            raise ValueError("The goal needs reported observations. Retrieve the requested data or explain the source gap.")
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

    def endorse(self, answer: str, references: list[str]) -> str:
        """Approve a reader-facing conclusion and the evidence IDs that support it after reviewing the board."""
        if not answer.strip() or not references or any(ref not in self.findings for ref in references):
            raise ValueError("Endorse a conclusion with existing evidence IDs.")
        self.check_evidence(references)
        self.approved = (answer.strip(), list(dict.fromkeys(references)))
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
        visual = "chart" in self.intent.deliverables if self.intent else re.search(r"\b(chart|plot|graph)\b", self.question, re.I)
        can_plot = any(f.query or (f.report and f.report.rows) or
                       (f.rows and not f.truncated and len(f.rows[0]) >= 2) for f in (self.findings[r] for r in refs))
        if graph and not Path(graph.filename).is_file():
            raise ValueError("The saved chart is unavailable. Render it again from the cited evidence.")
        if visual and not text_only(self.question) and not graph and (can_plot or self.intent):
            raise ValueError("Draw the requested chart from one of the cited evidence IDs before publishing.")
        if self.intent and "table" in self.intent.deliverables:
            if not any(f.query or (f.report and f.report.rows) or f.rows for f in (self.findings[r] for r in refs)):
                raise ValueError("Retrieve evidence that can be shown in the requested table before publishing.")
        return self.deliver(answer, refs, graph)

    def deliver(self, answer: str, refs: list[str], graph: Graph | None, status: str = "accepted") -> str:
        evidence = "\n".join(self.findings[r].display or self.findings[r].text for r in refs)
        reports = [self.findings[r].report for r in refs if self.findings[r].report]
        if len(reports) == 1:
            report = reports[0]
            self.route = "indicator_series" if report.time_series else "lookup_peer_comparison" if report.peer_comparison else "indicator_table"
            self.add_post(Post(author="query", tool=self.route, content=report))
        self.answer = Answer(status, f"{answer}\n\nSupporting evidence\n{evidence}" if evidence else answer, graph)
        self.yielded = True
        return "Published the answer."

    def finish(self, answer: str, references: list[str]) -> str:
        """Submit a supported answer for final delivery. A declared intent sends the draft to Evaluation for review.
        Cite existing evidence IDs. Draw a requested chart from a cited finding or have Interaction create it."""
        if self.intent:
            if not answer.strip() or not references or any(ref not in self.findings for ref in references):
                raise ValueError("Give a conclusion and existing evidence IDs.")
            self.check_evidence(references)
            self.draft = (answer.strip(), list(dict.fromkeys(references)))
            self.approved, self.completion_gap = None, None
            return "Evidence coverage verified. Submitted the draft for Evaluation."
        self.endorse(answer, references)
        return self.publish()

    def report_gap(self, answer: str, gap: str, references: list[str]) -> str:
        """Deliver useful partial findings after investigating a source or artifact gap. Describe exactly what remains unresolved."""
        if not gap.strip() or not self.findings or any(ref not in self.findings for ref in references):
            raise ValueError("Investigate the gap first, state it clearly, and cite only existing evidence IDs.")
        text = "\n\n".join(part for part in (answer.strip(), gap.strip()) if part)
        graph = self.graph[1] if self.graph and self.graph[0] in references else None
        return self.deliver(text, list(dict.fromkeys(references)), graph, "partial" if answer.strip() and references else "insufficient")

    def clarify(self, question: str) -> str:
        """Ask for a specific detail necessary to proceed. If part is already answerable, endorse and publish that part with the follow-up."""
        if not question.strip():
            raise ValueError("Ask for the specific missing detail.")
        self.answer = Answer("clarify", question.strip())
        self.yielded = True
        return "Requested clarification."

    def lookup_peer_comparison(self, place: str, metrics: list[str] | None = None, year: int | None = None,
                               scope: PeerScope = "province") -> str:
        """Retrieve a named home's rates and same-year medians and reporting counts for other reporting homes.
        Choose the same province or all reporting facilities. Omit metrics for all indicators and year for the latest period."""
        home = self.facility(place)
        names = tuple(dict.fromkeys(self.metric(metric) for metric in metrics)) if metrics else tuple(self.table.titles)
        self.spend_read()
        return self.remember_report(lookup_peer_report(home, names, year, self.table, scope))

    def source_methods(self):
        sources = (self.catalog, self.lookup_rates, self.read_rows, self.lookup_definitions)
        if self.table.locations:
            sources += (self.indicator_table, self.indicator_series, self.lookup_peer_comparison)
        return sources

    def tools(self, role: Role | Literal["coordinator"]):
        sources = self.source_methods()
        actions = {"interaction": (self.post, self.draw_graph, self.publish, self.clarify),
                   "query": (*sources, self.post),
                   "evaluation": (self.post, self.endorse),
                   "coordinator": (*sources, self.set_intent, self.draw_graph, self.finish,
                                   self.publish, self.report_gap, self.clarify)}
        methods = actions[role]
        return {f.__name__: FunctionTool(f, f.__doc__.strip()) for f in methods}

    async def execute(self, call: FunctionCall, tools, token) -> tuple[str, bool]:
        """Validate and execute one action, sharing lookup results and failed arguments across roles."""
        key = None
        try:
            tool = tools.get(call.name)
            if tool is None:
                raise ValueError(f"{call.name!r} is unavailable. Available tools: {', '.join(tools)}.")
            args = json.loads(call.arguments)
            if not isinstance(args, dict) or set(args) - set(tool.schema["parameters"]["properties"]):
                raise ValueError("Use the named arguments in this tool's schema.")
            # Share previous lookup results and errors across roles for this question.
            if any(method.__name__ == call.name for method in self.source_methods()):
                key = (call.name, json.dumps(args, sort_keys=True, ensure_ascii=False))
                if key in self.source_actions:
                    self.repeated_source, self.yielded = call.name, True
                    previous, failed = self.source_actions[key]
                    if failed:
                        return f"These arguments already failed. Change the request. {previous}", True
                    reference = previous.partition("]")[0].removeprefix("[")
                    return f"This request already returned {reference}. Reuse the existing evidence or change the request.", False
            result = str(await tool.run_json(args, cancellation_token=token)), False
        except (TypeError, ValueError) as exc:
            result = str(exc), True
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

    @message_handler
    async def act(self, message: Assignment, ctx: MessageContext) -> None:
        work = self.work
        messages = [SystemMessage(content=SHARED + "\n\n" + ROLES[self.role]),
                    UserMessage(content=work.state() + "\nCurrent assignment: " + message.task, source="coordinator")]
        work.yielded = False
        work.repeated_source = None
        # A specialist can take several steps before returning control to the coordinator.
        for _ in range(6):
            calls = await work.request_action(self.role, self.client, messages, list(self.actions.values()), ctx.cancellation_token)
            if isinstance(calls, str):
                work.record(self.role, "post", calls)
                return
            if not calls:
                return
            messages.append(AssistantMessage(content=calls, source=self.role))
            results = []
            for call in calls:
                if work.yielded:
                    break
                output, error = await work.execute(call, self.actions, ctx.cancellation_token)
                work.record(self.role, call.name, output)
                results.append(FunctionExecutionResult(name=call.name, call_id=call.id, content=output, is_error=error))
            if work.yielded:
                return
            messages.append(FunctionExecutionResultMessage(content=results))


async def collaborate(question: str, table: RateTable, client: ChatCompletionClient, directory: Path, budget: int,
                      history: tuple[dict, ...] = (), context: dict[str, str] | None = None,
                      provider: str | None = None, trace: Trace | None = None,
                      cancellation_token: CancellationToken | None = None) -> Board:
    cancellation_token = cancellation_token or CancellationToken()
    work = Workspace(question, table, directory, budget, history, context, provider, trace)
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
        work.answer = Answer("accepted", message.strip())
        work.record("coordinator", "reply", "Delivered a conversational response.")

    social = FunctionTool(reply, "Reply directly to a greeting, thanks, or a question about dashboard capabilities.")
    actions = {"assign": selector, "reply": social, **work.tools("coordinator")}
    runtime.start()
    invalid_actions = 0
    repeated_turns = 0
    recovered_stall = False
    active_role = "coordinator"

    async def delegate(role: Role, task: str) -> None:
        nonlocal active_role
        active_role = role
        work.record("coordinator", "assign", f"{role}: {task}")
        await runtime.send_message(Assignment(role, task), AgentId(role, "session"), cancellation_token=cancellation_token)

    async def recover_stall() -> bool:
        nonlocal recovered_stall, repeated_turns, invalid_actions
        if recovered_stall or not (work.intent or work.named_places):
            return False
        recovered_stall = True
        role: Role = "interaction" if work.approved else "query"
        goal = work.intent.goal if work.intent else work.resolved_question
        task = (f"The previous attempts stalled. Advance the original goal: {goal}\n"
                f"Current gap: {work.completion_gap or 'Inspect the board for evidence or deliverables still needed.'}\n"
                "Reuse findings and try a different action for any repeated lookup. Return the usable result or explain the limitation.")
        await delegate(role, task)
        work.repeated_source = None
        repeated_turns = invalid_actions = 0
        return True

    try:
        for _ in range(min(24, 2 * budget + 6)):
            active_role = "coordinator"
            # Leave out a tool that just repeated a lookup so the model can try another approach.
            stalled_tool = work.repeated_source
            available = {name: tool for name, tool in actions.items() if name != stalled_tool}
            messages = [SystemMessage(content=SHARED + "\n\n" + COORDINATOR),
                        UserMessage(content=work.state(), source="board")]
            calls = await work.request_action("coordinator", client, messages, list(available.values()), cancellation_token)
            try:
                if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], FunctionCall):
                    raise ValueError("Choose exactly one of the available tools using its schema.")
                call = calls[0]
                if call.name == "assign":
                    assignment = await selector.run_json(json.loads(call.arguments), cancellation_token=cancellation_token)
            except (TypeError, ValueError) as exc:
                work.record("coordinator", "assignment_error", str(exc))
                if work.approved:
                    try:
                        work.record("interaction", "publish", work.publish())
                    except ValueError as pending:
                        work.record("interaction", "publish", str(pending))
                    else:
                        break
                invalid_actions += 1
                if invalid_actions >= 2 and not await recover_stall():
                    break
                if work.answer is not None:
                    break
                continue
            work.repeated_source = None
            # Assignments pass control to a specialist. Other tools run on the coordinator's turn.
            if call.name == "assign":
                invalid_actions = 0
                await delegate(assignment.role, assignment.task)
            else:
                result, error = await work.execute(call, available, cancellation_token)
                if call.name == stalled_tool:
                    work.repeated_source = stalled_tool
                if call.name != "reply" or error:
                    work.record("coordinator", call.name, f"Tool error: {result}" if error else result)
                invalid_actions = 0
                # Submitting a draft starts review. Approval is a separate step before delivery.
                if call.name == "finish" and work.draft and not error:
                    await delegate("evaluation", "Review the draft against the declared intent and cited evidence. "
                                   "Endorse the corrected wording if supported, or post the specific gap to repair.")
                    if not work.approved:
                        work.completion_gap = "Evaluation did not endorse the draft. Address its feedback and submit a revision."
            # Try to publish the reviewed answer. Interaction can supply a missing deliverable.
            if work.intent and work.approved and work.answer is None:
                try:
                    work.record("interaction", "publish", work.publish())
                except ValueError as pending:
                    issue = str(pending)
                    if issue != work.completion_gap:
                        work.completion_gap = issue
                        await delegate("interaction", f"Complete delivery of the reviewed answer. {issue}")
            if work.answer is not None:
                break
            repeated_turns = repeated_turns + 1 if work.repeated_source else 0
            if repeated_turns >= 2 and not await recover_stall():
                break
            if work.answer is not None:
                break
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
        work.answer = Answer("insufficient", "Please try this question again in a moment.")
    finally:
        await runtime.close()
    if work.answer is None:
        if repeated_turns >= 2:
            reason = "the agent repeated a source request without advancing the evidence"
        elif invalid_actions >= 2:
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
    if work.answer is None and work.intent:
        usable = [ref for ref, finding in work.findings.items() if finding.report and finding.report.rows]
        if usable:
            ref = usable[-1]
            wording = work.findings[ref].report.summary
            try:
                work.check_evidence([ref])
            except ValueError as pending:
                gap = str(pending)
            else:
                gap = work.completion_gap or "The agent could not finish reviewing the requested interpretation."
            graph = work.graph[1] if work.graph and work.graph[0] == ref else None
            work.record("interaction", "report_gap", work.deliver(f"{wording}\n\n{gap}", [ref], graph, "partial"))
    answer = work.answer or Answer("insufficient", "The agents could not verify a complete answer within this run.")
    work.add_post(Post(author="interaction", content=answer))
    return Board(posts=tuple(work.posts), max_queries=budget, source_reads=work.source_reads, route=work.route,
                 resolved_question=work.resolved_question)
