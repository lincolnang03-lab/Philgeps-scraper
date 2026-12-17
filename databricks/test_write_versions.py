# Databricks notebook source
# MAGIC %md
# MAGIC # Test: writing keeps history
# MAGIC
# MAGIC Runs the real writer (`philgeps/delta_writer.py`) against a throwaway table, using three
# MAGIC saved notice pages from `tests/fixtures`, and checks the rules:
# MAGIC
# MAGIC 1. new notices are added as version 1
# MAGIC 2. a changed notice gets an extra row (version 2) and the old row is untouched
# MAGIC 3. an unchanged notice adds nothing, even if counters or the site's "last updated" moved
# MAGIC 4. loading the same batch twice adds nothing
# MAGIC 5. every row has a notice_id, version, published/updated/scraped/loaded dates, and
# MAGIC    (notice_id, version) is unique
# MAGIC
# MAGIC The table is dropped at the end, pass or fail.

# COMMAND ----------

# MAGIC %pip install -q requests beautifulsoup4

# COMMAND ----------

import copy
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, os.path.abspath(".."))
from philgeps.delta_writer import append_versions, check_primary_key, to_dataframe
from philgeps.mphilgeps import parse_notice
from philgeps.pipeline import prepare_rows

dbutils.widgets.text("catalog", "")
dbutils.widgets.text("schema", "")
CATALOG, SCHEMA = dbutils.widgets.get("catalog").strip(), dbutils.widgets.get("schema").strip()
if not (CATALOG and SCHEMA):
    raise ValueError("Set the catalog and schema widgets.")
TABLE = f"{CATALOG}.{SCHEMA}.test_notices_{uuid.uuid4().hex[:8]}"
FIXTURES = Path(os.path.abspath("../tests/fixtures"))


def scraped(ref_id, when, **changes):
    r = parse_notice((FIXTURES / f"mphilgeps_{ref_id}.html").read_text(encoding="utf-8"), ref_id)
    r["scraped_at"] = when
    r.update(changes)
    return r


def load(raw, run_id):
    return append_versions(spark, to_dataframe(spark, prepare_rows(raw)), TABLE, run_id)


print("scratch table:", TABLE)

# COMMAND ----------

try:
    # Day 1: two notices seen for the first time.
    c1 = load([scraped("207863", "2026-12-17T00:00:00Z"),
               scraped("207109", "2026-12-17T00:00:00Z")], "test-1")
    assert c1 == {"in_batch": 2, "new": 2, "updated": 0, "unchanged": 0}, c1

    # Day 2: 207863 unchanged except counters and the site's "last updated";
    # 207109 closed; 190000 is new.
    day2 = [scraped("207863", "2026-12-18T00:00:00Z", downloads="9",
                    last_updated_at="17-Dec-2026 04:01 PM"),
            scraped("207109", "2026-12-18T00:00:00Z", status="Closed"),
            scraped("190000", "2026-12-18T00:00:00Z")]
    c2 = load(day2, "test-2")
    assert c2 == {"in_batch": 3, "new": 1, "updated": 1, "unchanged": 1}, c2

    # Day 3: the same pages again: nothing to add.
    c3 = load(copy.deepcopy(day2), "test-3")
    assert c3 == {"in_batch": 3, "new": 0, "updated": 0, "unchanged": 3}, c3

    # A run_id can only be loaded once.
    try:
        load(day2, "test-2")
        raise AssertionError("re-using a run_id should fail")
    except ValueError:
        pass

    rows = {(r.notice_id, r.version): r for r in spark.table(TABLE).collect()}
    assert sorted(rows) == [("mphilgeps-190000", 1), ("mphilgeps-207109", 1),
                            ("mphilgeps-207109", 2), ("mphilgeps-207863", 1)], sorted(rows)
    v1, v2 = rows[("mphilgeps-207109", 1)], rows[("mphilgeps-207109", 2)]
    assert (v1.status, v1.run_id) == ("Published", "test-1"), "version 1 must be left as it was"
    assert (v2.status, v2.run_id) == ("Closed", "test-2")
    assert v2.scraped_at > v1.scraped_at and v2.loaded_at > v1.loaded_at
    for r in rows.values():
        assert r.notice_id and r.version and r.published_at and r.last_updated_at \
            and r.scraped_at and r.loaded_at, r
    latest = {r.notice_id: r for r in spark.table(TABLE + "_latest").collect()}
    assert latest["mphilgeps-207109"].version == 2 and latest["mphilgeps-207109"].status == "Closed"
    assert len(latest) == 3
    check_primary_key(spark, TABLE)
    print("ALL CHECKS PASSED")
    display(spark.sql(f"SELECT notice_id, version, status, published_at, last_updated_at, "
                      f"scraped_at, loaded_at, run_id FROM {TABLE} ORDER BY notice_id, version"))
finally:
    spark.sql(f"DROP VIEW IF EXISTS {TABLE}_latest")
    spark.sql(f"DROP TABLE IF EXISTS {TABLE}")

# COMMAND ----------

dbutils.notebook.exit("ALL CHECKS PASSED")  # only reached when every assert above held
