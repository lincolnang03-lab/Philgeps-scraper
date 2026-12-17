# Databricks notebook source
# MAGIC %md
# MAGIC # 3. Write to the notices table
# MAGIC
# MAGIC Appends the staged rows to `<table>`, keeping history (`philgeps/delta_writer.py`):
# MAGIC
# MAGIC | Staged notice | What happens |
# MAGIC |---|---|
# MAGIC | not in the table yet | added as `version` 1 |
# MAGIC | in the table, content changed (`row_hash` differs from its latest version) | added as a new row, `version` + 1; older rows stay |
# MAGIC | in the table, nothing changed | skipped |
# MAGIC
# MAGIC Key: `notice_id` is the same notice across time; (`notice_id`, `version`) is the primary key.
# MAGIC Every row has `published_at`, `last_updated_at` (from the site), `scraped_at` (fetched) and
# MAGIC `loaded_at` (written). `<table>_latest` is a view with only the newest version of each notice.

# COMMAND ----------

import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.abspath(".."))
from philgeps.delta_writer import append_versions, check_primary_key

for name, default in [("catalog", ""), ("schema", ""), ("table", "notices"), ("run_id", "")]:
    dbutils.widgets.text(name, default)
W = {k: dbutils.widgets.get(k).strip() for k in dbutils.widgets.getAll()}
if not (W["catalog"] and W["schema"]):
    raise ValueError("Set the catalog and schema widgets (the job passes them as parameters).")

TABLE = f"{W['catalog']}.{W['schema']}.{W['table']}"
STAGING = TABLE + "_staging"
# The job passes {{job.run_id}}; a manual run gets a timestamp.
run_id = W["run_id"] if W["run_id"] and "{{" not in W["run_id"] else \
    "manual-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

# COMMAND ----------

counts = append_versions(spark, spark.table(STAGING), TABLE, run_id)
check_primary_key(spark, TABLE)
print(f"run {run_id}: {counts['in_batch']} notices in batch -> {counts['new']} new, "
      f"{counts['updated']} updated (new version), {counts['unchanged']} unchanged")
dbutils.jobs.taskValues.set(key="counts", value=counts)

# COMMAND ----------

display(spark.sql(f"""
    SELECT source, count(DISTINCT notice_id) AS notices, count(*) AS rows,
           max(version) AS max_version, max(loaded_at) AS last_loaded
    FROM {TABLE} GROUP BY source"""))
