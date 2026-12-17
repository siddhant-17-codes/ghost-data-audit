"""SQLite-compatible SQL snapshots, executed in an in-memory database (AGENTS.md 6.1 says they may be).

Why execute instead of regex-parsing the INSERTs: the files are valid SQL with a JSON column and
CHECK constraints, and executing them makes the engine the parser, so no quoting rule of ours can
drift from the data.

**Primary and replica tables stay separate copies** (T3, replica drift). Every row carries
``db_copy`` = the table's role ("primary", "read_replica", "replica_eu_west", "failover_replica",
"inventory"); this module never merges them. Whether a replica row the primary no longer has is
a violation is decided later, from the two copies' observations.

Three layouts exist (checked against all 24 files; anything else is a ParseError):
  * inventory   - typed tables + ``snapshot_scope`` (per-system capture time),
  * topology    - ``customer_data_<copy>`` tables holding ``record_json`` (same record shape as the
                  JSON bundles, so rows are mapped by the shared ``record_observation``),
  * single-purpose - ``customer_profiles_<copy>`` (accounts) and ``search_documents_primary``.
"""
import json
import re
import sqlite3

from evidence.common import Coverage, FileContext, ParseError, record_observation
from evidence.schema import Observation

P = "sql"

# inventory table -> (system_id, JSON-bundle collection whose record shape it mirrors)
INVENTORY = {
    "customer_profiles": ("account_service", "customer_profiles"),
    "customer_search_documents": ("search_service", "customer_search_documents"),
    "customer_analytics_profiles": ("analytics_platform", "customer_analytics_reports"),
    "support_records": ("support_platform", "support_conversations"),
    "customer_exports": ("export_service", "customer_export_jobs"),
    "connector_subscriptions": ("integration_service", "connector_configurations"),
    "backup_restore_entries": ("backup_service", "backup_catalog"),
    "security_audit_records": ("security_service", "security_audit_events"),
}
BOOL_COLUMNS = {"enabled", "restore_allowed"}


def parse(ctx: FileContext):
    text = ctx.abs_path.read_text(encoding="utf-8")
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    try:
        con.executescript(text)
    except sqlite3.Error as e:
        raise ParseError(f"{ctx.path}: SQL failed to execute ({e})") from e
    cov = Coverage(units_label="rows")
    tables = [r["name"] for r in con.execute("select name from sqlite_master where type='table' order by name")]
    scope = {}
    if "snapshot_scope" in tables:
        scope = {r["origin_system"]: r["captured_at"] for r in con.execute("select * from snapshot_scope")}
    out = []
    for table in tables:
        rows = con.execute(f'select rowid as _rowid_, * from "{table}" order by rowid').fetchall()
        if table == "snapshot_scope":
            for r in rows:
                cov.units += 1
                out.append(Observation(source_id=ctx.file_id, source_kind="file", parser=P,
                                       line_ref=f"{ctx.path}:{table}#{r['_rowid_']}", source_time=r["captured_at"],
                                       capture_time=ctx.captured_at, system_id=r["origin_system"],
                                       record_type="SNAPSHOT_SCOPE", db_copy="inventory",
                                       snapshot_time=r["captured_at"]))
                cov.emit()
            continue
        handler = _classify(table)
        if handler is None:
            raise ParseError(f"{ctx.path}: unknown table {table!r}")
        if not rows:
            cov.units += 1
            system = handler.empty_system(table)
            out.append(Observation(source_id=ctx.file_id, source_kind="file", parser=P,
                                   line_ref=f"{ctx.path}:{table}", source_time=scope.get(system),
                                   capture_time=ctx.captured_at, system_id=system, db_copy=handler.copy(table),
                                   record_type="COLLECTION_EMPTY", snapshot_time=_snapshot_time(handler, scope, system, ctx),
                                   fields={"collection": table}))
            cov.emit()
            continue
        for r in rows:
            cov.units += 1
            ref = f"{ctx.path}:{table}#{r['_rowid_']}"
            try:
                out.append(handler.observe(ctx, table, dict(r), ref, scope))
                cov.emit()
            except (ParseError, KeyError, ValueError) as e:
                cov.fail(ref, f"{type(e).__name__}: {e}")
    con.close()
    return out, cov


def _snapshot_time(handler, scope, system, ctx):
    """When the table's system was snapshotted, or None if the file does not declare it covered.
    Inventory files list the covered systems in `snapshot_scope`; a table of an unlisted system is
    data, not coverage (evidence_90 lists only account_service although all its tables exist).
    Files without a scope table are a single database snapshot taken at the manifest time."""
    if isinstance(handler, _Inventory):
        return scope.get(system)
    return ctx.captured_at


class _Inventory:
    def copy(self, table): return "inventory"
    def empty_system(self, table): return INVENTORY[table][0]

    def observe(self, ctx, table, row, ref, scope):
        system, collection = INVENTORY[table]
        row.pop("_rowid_")
        for c in BOOL_COLUMNS & row.keys():
            row[c] = bool(row[c])
        extra = {"scope_captured_at": scope.get(system)}
        if "event_code" in row:
            extra.update(event_code=row["event_code"], retention_until=row["retention_until"])
        return record_observation(rec=row, system_id=system, collection=collection, ctx=ctx,
                                  source_time=row["updated_at"], line_ref=ref, parser=P, db_copy="inventory",
                                  extra=extra, snapshot_time=scope.get(system))


class _Topology:
    """``customer_data_<copy>``: resource_id, origin_system, collection_name, record_json, updated_at."""
    def copy(self, table): return table[len("customer_data_"):]
    def empty_system(self, table): return None

    def observe(self, ctx, table, row, ref, scope):
        rec = json.loads(row["record_json"])
        if rec.get("resource_id") != row["resource_id"]:
            raise ParseError(f"row resource_id {row['resource_id']!r} != record_json {rec.get('resource_id')!r}")
        return record_observation(rec=rec, system_id=row["origin_system"], collection=row["collection_name"],
                                  ctx=ctx, source_time=row["updated_at"], line_ref=ref, parser=P,
                                  db_copy=self.copy(table), snapshot_time=ctx.captured_at)


class _Accounts:
    """``customer_profiles_primary`` / ``_failover_replica`` (evidence_54-style drift file)."""
    def copy(self, table): return table[len("customer_profiles_"):]
    def empty_system(self, table): return "account_service"

    def observe(self, ctx, table, row, ref, scope):
        row.pop("_rowid_")
        return record_observation(rec=row, system_id="account_service", collection="customer_profiles", ctx=ctx,
                                  source_time=row["updated_at"], line_ref=ref, parser=P, db_copy=self.copy(table),
                                  snapshot_time=ctx.captured_at)


class _SearchPrimary:
    def copy(self, table): return "primary"
    def empty_system(self, table): return "search_service"

    def observe(self, ctx, table, row, ref, scope):
        row.pop("_rowid_")
        # ``source_resource_id`` is the account the document was indexed from: kept for linking later.
        src = row.pop("source_resource_id")
        return record_observation(rec=row, system_id="search_service", collection="customer_search_documents",
                                  ctx=ctx, source_time=row["indexed_at"], line_ref=ref, parser=P, db_copy="primary",
                                  extra={"source_resource_id": src}, snapshot_time=ctx.captured_at)


def _classify(table):
    if table in INVENTORY:
        return _Inventory()
    if re.fullmatch(r"customer_data_[a-z_]+", table):
        return _Topology()
    if re.fullmatch(r"customer_profiles_(primary|failover_replica)", table):
        return _Accounts()
    if table == "search_documents_primary":
        return _SearchPrimary()
    return None
