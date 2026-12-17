# Databricks notebook source
# MAGIC %md
# MAGIC # 2. Clean and prepare
# MAGIC
# MAGIC Reads one raw scrape file from the volume and turns it into table rows
# MAGIC (`philgeps/pipeline.py`):
# MAGIC
# MAGIC * text dates → real dates (`published_at`, `last_updated_at`, `closing_at`, Philippine time),
# MAGIC   budgets and counts → numbers
# MAGIC * `notice_id` (same notice across time) and `row_hash` (fingerprint used to detect changes)
# MAGIC * sector (from the items' UNSPSC codes), region, budget bracket
# MAGIC * phone numbers and emails removed from the description; `description_clean` without the
# MAGIC   standard template sentences
# MAGIC
# MAGIC The result goes to `<table>_staging`, replaced on every run. Task 3 appends it to the table.
# MAGIC
# MAGIC The raw file is the one task 1 just wrote. When running this notebook by hand, set
# MAGIC `raw_path`, or leave it blank to use the newest file. Old-site notices (the PhilGEPS 1.5
# MAGIC `notices.json` export) can be loaded the same way by pointing `raw_path` at that file.

# COMMAND ----------

import glob
import json
import os
import sys

sys.path.insert(0, os.path.abspath(".."))
from philgeps.delta_writer import to_dataframe
from philgeps.pipeline import prepare_rows

for name, default in [("catalog", ""), ("schema", ""), ("volume", "raw"), ("table", "notices"),
                      ("raw_path", "")]:
    dbutils.widgets.text(name, default)
W = {k: dbutils.widgets.get(k).strip() for k in dbutils.widgets.getAll()}
if not (W["catalog"] and W["schema"]):
    raise ValueError("Set the catalog and schema widgets (the job passes them as parameters).")

TABLE = f"{W['catalog']}.{W['schema']}.{W['table']}"
STAGING = TABLE + "_staging"

raw_path = W["raw_path"] or dbutils.jobs.taskValues.get(
    taskKey="scrape", key="raw_path", default="", debugValue="")
if not raw_path:
    files = sorted(glob.glob(f"/Volumes/{W['catalog']}/{W['schema']}/{W['volume']}/mphilgeps/*/scrape_*.json"))
    if not files:
        raise FileNotFoundError("No scrape files yet; run 01_scrape first or set raw_path.")
    raw_path = files[-1]
print("reading", raw_path)

# COMMAND ----------

with open(raw_path, encoding="utf-8") as f:
    raw = json.load(f)

# Recent stored notices help tell template sentences apart from notice-specific text.
corpus = []
if spark.catalog.tableExists(TABLE):
    corpus = [r.asDict() for r in spark.sql(f"""
        SELECT procuring_entity, description FROM (
          SELECT * FROM {TABLE}
          QUALIFY row_number() OVER (PARTITION BY notice_id ORDER BY version DESC) = 1)
        WHERE description IS NOT NULL
        ORDER BY published_at DESC NULLS LAST
        LIMIT 5000""").collect()]

rows = prepare_rows(raw, corpus)
print(f"{len(raw)} raw notices -> {len(rows)} rows (corpus: {len(corpus)} stored notices)")

# COMMAND ----------

df = to_dataframe(spark, rows)
df.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(STAGING)
staged = spark.table(STAGING)
print("staged", staged.count(), "rows in", STAGING)
display(staged.groupBy("source", "sector").count().orderBy("source", "count", ascending=False))
