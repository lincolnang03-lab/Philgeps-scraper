"""Write prepared notices to the Delta table, keeping every version.

Rules (see pipeline.py for the columns):

* A notice not in the table yet is appended as version 1.
* A notice whose row_hash differs from its latest stored version is appended as
  the next version. Older versions are never updated or deleted.
* A notice whose row_hash matches its latest version is skipped.

(notice_id, version) is declared as the table's primary key. Unity Catalog does
not enforce primary keys, so check_primary_key() verifies it after each write.
Run one writer at a time (the job sets max_concurrent_runs = 1).

Needs Spark, so it only runs on Databricks; the logic it relies on (hashing,
cleaning) is unit-tested in tests/test_pipeline.py, and
databricks/test_write_versions.py tests this module against a scratch table.
"""
from __future__ import annotations

from typing import Dict, List

from .pipeline import COLUMNS

ITEM_FIELDS = ["item_no", "unspsc", "lot_name", "lot_description", "quantity", "unit", "abc"]
WRITER_COLUMNS = {"version", "loaded_at", "run_id"}
STAGING_COLUMNS = [c for c in COLUMNS if c[0] not in WRITER_COLUMNS]
STAGING_SCHEMA = ", ".join("%s %s" % (c, t.replace(" NOT NULL", "")) for c, t, _ in STAGING_COLUMNS)


def _sql_string(s: str) -> str:
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def create_table(spark, table: str) -> None:
    cols = []
    for name, typ, comment in COLUMNS:
        cols.append("%s %s%s" % (name, typ, " COMMENT " + _sql_string(comment) if comment else ""))
    pk = table.split(".")[-1] + "_pk"
    spark.sql(
        "CREATE TABLE IF NOT EXISTS %s (%s, CONSTRAINT %s PRIMARY KEY (notice_id, version)) "
        "COMMENT %s" % (table, ", ".join(cols), pk, _sql_string(
            "PhilGEPS bid notices, one row per version. New notices are added as version 1; "
            "a notice that changed gets a new row with the next version; nothing is overwritten.")))
    create_latest_view(spark, table)


def create_latest_view(spark, table: str) -> None:
    spark.sql(
        "CREATE OR REPLACE VIEW %s_latest COMMENT %s AS SELECT * FROM %s "
        "QUALIFY row_number() OVER (PARTITION BY notice_id ORDER BY version DESC) = 1"
        % (table, _sql_string("Latest version of each PhilGEPS notice"), table))


def to_dataframe(spark, rows: List[Dict]):
    """prepare_rows() output -> DataFrame with the staging schema."""
    names = [c for c, _, _ in STAGING_COLUMNS]

    def as_tuple(r):
        values = []
        for n in names:
            v = r.get(n)
            if n == "line_items" and v is not None:
                v = [tuple(it.get(k) for k in ITEM_FIELDS) for it in v]
            values.append(v)
        return tuple(values)

    return spark.createDataFrame([as_tuple(r) for r in rows], schema=STAGING_SCHEMA)


def append_versions(spark, staging_df, table: str, run_id: str) -> Dict[str, int]:
    """Append new notices and changed notices as new versions. Returns counts."""
    from pyspark.sql import functions as F

    create_table(spark, table)
    dupes = staging_df.groupBy("notice_id").count().where("count > 1").count()
    if dupes:
        raise ValueError("%d notices appear more than once in this batch" % dupes)
    if spark.sql("SELECT 1 FROM %s WHERE run_id = %s LIMIT 1" % (table, _sql_string(run_id))).count():
        raise ValueError("run_id %s was already loaded; use a new run_id" % run_id)

    latest = spark.sql(
        "SELECT notice_id, max(version) AS prev_version, max_by(row_hash, version) AS prev_hash "
        "FROM %s GROUP BY notice_id" % table)
    out = (staging_df.join(latest, "notice_id", "left")
           .where(F.col("prev_hash").isNull() | (F.col("prev_hash") != F.col("row_hash")))
           .withColumn("version", (F.coalesce(F.col("prev_version"), F.lit(0)) + 1).cast("int"))
           .withColumn("loaded_at", F.current_timestamp())
           .withColumn("run_id", F.lit(run_id))
           .select(*[c for c, _, _ in COLUMNS]))
    out.write.mode("append").saveAsTable(table)

    written = spark.sql(
        "SELECT count_if(version = 1) AS new, count_if(version > 1) AS updated FROM %s "
        "WHERE run_id = %s" % (table, _sql_string(run_id))).first()
    batch = staging_df.count()
    return {"in_batch": batch, "new": written.new, "updated": written.updated,
            "unchanged": batch - written.new - written.updated}


def check_primary_key(spark, table: str) -> None:
    bad = spark.sql(
        "SELECT count(*) AS n FROM (SELECT notice_id, version FROM %s "
        "GROUP BY notice_id, version HAVING count(*) > 1)" % table).first().n
    nulls = spark.sql(
        "SELECT count(*) AS n FROM %s WHERE notice_id IS NULL OR version IS NULL" % table).first().n
    gaps = spark.sql(
        "SELECT count(*) AS n FROM (SELECT notice_id FROM %s GROUP BY notice_id "
        "HAVING max(version) <> count(*) OR min(version) <> 1)" % table).first().n
    if bad or nulls or gaps:
        raise AssertionError("%s: %d duplicate keys, %d null keys, %d notices with version gaps"
                             % (table, bad, nulls, gaps))
