"""One request's read-only relational workspace for model-proposed calculations."""
import re
import sqlite3
from dataclasses import dataclass
from statistics import StatisticsError, correlation, linear_regression
from threading import Lock

from .home_reports import DIRECTIONS
from .cihi import words
from .questions import selected_years


def sql_schema(scoped):
    """The same compact reference accompanies initial planning and repair feedback."""
    schema = {
        "rates": "place TEXT, province TEXT, metric TEXT, year INTEGER, rate REAL, direction TEXT (Lower/Higher), favorable_rate REAL",
        "worksheet": "Original workbook columns as text. Only this table uses Indicator.",
    }
    if scoped:
        schema["cohort"] = "Same columns as rates, already filtered to the selected geography and years."
        schema["cohort_trends"] = ("place, province, metric, first_year, last_year, years_reported, annual_change. "
                                   "One row per facility and metric. Positive annual_change means improvement "
                                   "in percentage points per year, NULL with fewer than two years.")
    return schema


@dataclass(frozen=True)
class Cohort:
    provinces: tuple[str, ...]
    years: tuple[int, ...]
    reporting_years: tuple[int, ...]
    homes: int

    @classmethod
    def discover(cls, table, question):
        # Geography is a dimension of facility records even without provincial totals.
        regions = {h.province for h in table.locations if h.level == "Facility" and h.province}
        text = f" {words(question)} "
        selected = tuple(sorted(p for p in regions if f" {words(p)} " in text))
        if not selected:
            return None
        sites = [s for h, s in table.locations.items() if h.level == "Facility" and h.province in selected]
        available = {y for s in sites for values in s.values() for y in values}
        if not available:
            return None
        try:
            years = selected_years(question, available)
        except ValueError:
            return None
        reporting = tuple(sorted(available.intersection(years)))
        count = sum(any(y in reporting for values in s.values() for y in values) for s in sites)
        return cls(selected, years, reporting, count)


class Slope:
    """Least-squares change per unit of x, using all non-null pairs."""
    def __init__(self):
        self.x, self.y = [], []

    def step(self, y, x):
        if x is not None and y is not None:
            self.x.append(float(x))
            self.y.append(float(y))

    def finalize(self):
        if len(set(self.x)) > 1:
            return linear_regression(self.x, self.y).slope


class Correlation(Slope):
    """Descriptive Pearson r over non-null pairs. No inference from arbitrary SQL joins."""
    def finalize(self):
        try:
            return correlation(self.x, self.y)
        except StatisticsError:
            return None


def quote(name):
    return '"' + name.replace('"', '""') + '"'


class DataWorkspace:
    """AutoGen can run consecutive tool calls and cleanup on different threads."""

    def __init__(self, table, cohort=None):
        self.table = table
        self.cohort = cohort
        self.db = None
        self.lock = Lock()
        self.closed = False

    def query(self, sql, limit, *, sources=None):
        with self.lock:
            if self.closed:
                raise ValueError("The analysis session has ended.")
            if self.db is None:
                self.db = open_workspace(self.table, self.cohort)
            return select_rows(self.db, sql, limit, sources=sources, scoped=self.cohort is not None)

    def close(self):
        with self.lock:
            self.closed = True
            if self.db is not None:
                self.db.close()
                self.db = None


def open_workspace(table, cohort=None):
    db = sqlite3.connect(":memory:", check_same_thread=False)
    try:
        if hasattr(sqlite3, "SQLITE_DBCONFIG_DQS_DML"):
            db.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("""CREATE TABLE rates(place TEXT, province TEXT, metric TEXT, year INTEGER,
                      rate REAL, direction TEXT, favorable_rate REAL GENERATED ALWAYS AS
                      (CASE direction WHEN 'Lower' THEN -rate WHEN 'Higher' THEN rate END) STORED)""")
        db.executemany("INSERT INTO rates VALUES (?,?,?,?,?,?)", (
            (home.name, home.province, metric, year, float(rate), DIRECTIONS.get(metric))
            for home, series in table.locations.items() if home.level == "Facility"
            for metric, history in series.items() for year, rate in history.items()
        ))
        db.execute("CREATE INDEX by_metric ON rates(metric,year,place)")
        db.execute("CREATE INDEX by_place ON rates(place,year,metric)")
        db.create_aggregate("slope", 2, Slope)
        db.create_aggregate("corr", 2, Correlation)
        if cohort:
            regions = ",".join("?" for _ in cohort.provinces)
            years = ",".join("?" for _ in cohort.reporting_years)
            db.execute(f"""CREATE TABLE cohort AS SELECT *
                FROM rates WHERE province IN ({regions}) AND year IN ({years})""",
                (*cohort.provinces, *cohort.reporting_years))
            # Keep each measure separate. The analyst decides eligibility, aggregation and ranking.
            db.execute("""CREATE TABLE cohort_trends AS
                SELECT place, province, metric, min(year) AS first_year, max(year) AS last_year,
                       count(DISTINCT year) AS years_reported, slope(favorable_rate, year) AS annual_change
                FROM cohort GROUP BY place, province, metric""")
        # Include only columns in this variant, preserving blanks and suppression labels.
        columns = ", ".join(quote(name) + " TEXT" for name in table.columns)
        db.execute(f"CREATE TABLE worksheet({columns})")
        with table.open_rows() as rows:
            placeholders = ",".join("?" for _ in table.columns)
            db.executemany(f"INSERT INTO worksheet VALUES ({placeholders})", rows)
        db.commit()
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 16000)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 100000)
        db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 64)
        db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        db.set_authorizer(authorize)
        return db
    except Exception:
        db.close()
        raise


def authorize(action, table, column, database, origin):
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and table in ("rates", "worksheet", "cohort", "cohort_trends") and database in ("main", None):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and column in {
        "corr", "slope", "abs", "avg", "coalesce", "count", "dense_rank", "first_value", "ifnull", "instr",
        "lag", "last_value", "lead", "length", "like", "lower", "max", "min", "ntile",
        "nullif", "percent_rank", "rank", "replace", "round", "row_number", "sqrt",
        "substr", "sum", "total", "trim", "upper", "cume_dist",
    }:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def check_expression(sql, scoped):
    # SQLite silently converts nonnumeric strings to zero in arithmetic. Check common
    # mistakes before execution, ignoring string literals and SQL comments.
    code = re.sub(r"'(?:''|[^'])*'|--[^\n]*|/\*.*?\*/", " ", sql, flags=re.S)
    code = re.sub(r'["`\[\]]', '', code.casefold())
    direction = r"(?:\w+\s*\.\s*)?\bdirection\b"
    if re.search(rf"[-+*/%]\s*{direction}|{direction}\s*[-+*/%]|\b(?:avg|sum|total)\s*\(\s*{direction}\s*\)", code):
        raise ValueError("direction is text (Lower/Higher). Arithmetic would silently produce zeros. "
                         "Use favorable_rate for oriented levels or slope(favorable_rate, year) for change.")
    for name in sql_schema(scoped):
        if re.search(rf"\b{name}\s*(?:\([^()]*\)\s*)?as\s*(?:(?:not\s+)?materialized\s*)?\(", code):
            raise ValueError(f"{name} already exists. Read FROM {name} directly or rename your CTE.")


def select_rows(db, sql, limit, *, sources=None, scoped=False):
    if not 1 <= limit <= 100:
        raise ValueError("Choose 1 to 100 displayed rows. Aggregate over the full source in SQL.")
    if not sql.strip() or sql.split()[0].upper() not in {"SELECT", "WITH"}:
        raise ValueError("Start with SELECT or WITH. Only read-only queries are available.")
    # Bound computational work (e.g. accidental Cartesian products), independent of model latency.
    steps = 0

    def check_work():
        nonlocal steps
        steps += 1
        return steps > 5000

    if sources is None:
        sources = set()
    tables = ", ".join(sql_schema(scoped))
    check_expression(sql, scoped)

    def track_reads(action, table, column, database, origin):
        if action == sqlite3.SQLITE_READ:
            sources.add(table)
        return authorize(action, table, column, database, origin)

    db.set_authorizer(track_reads)
    db.set_progress_handler(check_work, 10000)
    try:
        cursor = db.execute(sql)
        if not sources:
            raise ValueError(f"The calculation must read from {tables}.")
        columns = [c[0] for c in cursor.description]
        if len(set(columns)) != len(columns):
            raise ValueError("Use AS to give each output column a distinct name.")
        data = cursor.fetchmany(limit + 1)
        rows = [{k: str(v) if v is not None else "" for k, v in zip(columns, row)} for row in data[:limit]]
        return rows, len(data) > limit
    except sqlite3.Error as exc:
        if str(exc) == "interrupted":
            raise ValueError("Calculation too large. Filter before joining or aggregate in a CTE.") from None
        raise ValueError(f"SQLite: {exc}. Check projected CTE columns and use this schema: {sql_schema(scoped)}") from None
    finally:
        db.set_progress_handler(None, 0)
        db.set_authorizer(authorize)
