"""One request's read-only relational workspace for model-proposed calculations."""
import sqlite3
from threading import Lock

from .home_reports import DIRECTIONS


def quote(name):
    return '"' + name.replace('"', '""') + '"'


class DataWorkspace:
    """AutoGen can run consecutive tool calls and cleanup on different threads."""

    def __init__(self, table):
        self.table = table
        self.db = None
        self.lock = Lock()
        self.closed = False

    def query(self, sql, limit):
        with self.lock:
            if self.closed:
                raise ValueError("The analysis session has ended.")
            if self.db is None:
                self.db = open_workspace(self.table)
            return select_rows(self.db, sql, limit)

    def close(self):
        with self.lock:
            self.closed = True
            if self.db is not None:
                self.db.close()
                self.db = None


def open_workspace(table):
    db = sqlite3.connect(":memory:", check_same_thread=False)
    try:
        if hasattr(sqlite3, "SQLITE_DBCONFIG_DQS_DML"):
            db.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("CREATE TABLE rates(place TEXT, province TEXT, metric TEXT, year INTEGER, rate REAL, direction TEXT)")
        db.executemany("INSERT INTO rates VALUES (?,?,?,?,?,?)", (
            (home.name, home.province, metric, year, float(rate), DIRECTIONS.get(metric))
            for home, series in table.locations.items() if home.level == "Facility"
            for metric, history in series.items() for year, rate in history.items()
        ))
        db.execute("CREATE INDEX by_metric ON rates(metric,year,place)")
        db.execute("CREATE INDEX by_place ON rates(place,year,metric)")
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
    if action == sqlite3.SQLITE_READ and table in ("rates", "worksheet") and database in ("main", None):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and column in {
        "abs", "avg", "coalesce", "count", "dense_rank", "first_value", "ifnull", "instr",
        "lag", "last_value", "lead", "length", "like", "lower", "max", "min", "ntile",
        "nullif", "percent_rank", "rank", "replace", "round", "row_number", "sqrt",
        "substr", "sum", "total", "trim", "upper", "cume_dist",
    }:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def select_rows(db, sql, limit):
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

    sources = set()

    def track_reads(action, table, column, database, origin):
        if action == sqlite3.SQLITE_READ:
            sources.add(table)
        return authorize(action, table, column, database, origin)

    db.set_authorizer(track_reads)
    db.set_progress_handler(check_work, 10000)
    try:
        cursor = db.execute(sql)
        if not sources:
            raise ValueError("The calculation must read from rates or worksheet.")
        columns = [c[0] for c in cursor.description]
        if len(set(columns)) != len(columns):
            raise ValueError("Use AS to give each output column a distinct name.")
        data = cursor.fetchmany(limit + 1)
        rows = [{k: str(v) if v is not None else "" for k, v in zip(columns, row)} for row in data[:limit]]
        return rows, len(data) > limit
    except sqlite3.Error as exc:
        if str(exc) == "interrupted":
            raise ValueError("Calculation too large. Filter before joining or aggregate in a CTE.") from None
        raise ValueError(f"SQLite: {exc}. Use one SELECT on rates or worksheet. Check column names and functions.") from None
    finally:
        db.set_progress_handler(None, 0)
        db.set_authorizer(authorize)
