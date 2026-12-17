# Databricks notebook source
# MAGIC %md
# MAGIC # 1. Scrape PhilGEPS
# MAGIC
# MAGIC Fetches notices from the Modernized PhilGEPS public Bulletin Board (philgeps.gov.ph) and
# MAGIC saves them, unchanged, as one JSON file in the volume. Task 2 cleans that file; task 3
# MAGIC writes it to the table.
# MAGIC
# MAGIC Which notices are fetched:
# MAGIC * **New ones.** Notice numbers count up, so every number above the highest one already
# MAGIC   in the table, up to the newest on the Bulletin Board. Numbers in the last `lookback_ids`
# MAGIC   that aren't in the table yet are tried again, in case they were published late.
# MAGIC * **Still-open ones, to catch updates.** Notices whose closing date hasn't passed (or
# MAGIC   passed in the last day) and that weren't fetched in the last `refresh_after_hours`,
# MAGIC   oldest first, up to `max_refresh`.
# MAGIC
# MAGIC On the first run (empty table) it starts `first_run_ids` numbers below the newest notice,
# MAGIC about one day of notices per 1,500. Set `start_id` to backfill from a specific number.

# COMMAND ----------

# MAGIC %pip install -q requests beautifulsoup4

# COMMAND ----------

import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.abspath(".."))  # repo root; this notebook lives in databricks/
from philgeps import mphilgeps

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", force=True)
logging.getLogger("py4j").setLevel(logging.WARNING)

for name, default in [("catalog", ""), ("schema", ""), ("volume", "raw"), ("table", "notices"),
                      ("max_new", "5000"), ("max_refresh", "2000"), ("refresh_after_hours", "20"),
                      ("lookback_ids", "3000"), ("first_run_ids", "1500"), ("start_id", ""),
                      ("workers", "3")]:
    dbutils.widgets.text(name, default)
W = {k: dbutils.widgets.get(k).strip() for k in dbutils.widgets.getAll()}
if not (W["catalog"] and W["schema"]):
    raise ValueError("Set the catalog and schema widgets (the job passes them as parameters).")

TABLE = f"{W['catalog']}.{W['schema']}.{W['table']}"
OUT_DIR = f"/Volumes/{W['catalog']}/{W['schema']}/{W['volume']}/mphilgeps"
client = mphilgeps.Client(mphilgeps.Settings(workers=int(W["workers"])))
print("table:", TABLE, "| raw files:", OUT_DIR)

# COMMAND ----------

# Work out which notice numbers to fetch.
exists = spark.catalog.tableExists(TABLE)
newest = client.newest_id()
max_id = None
if exists:
    max_id = spark.sql(f"SELECT max(cast(ref_id AS INT)) AS m FROM {TABLE} "
                       "WHERE source = 'mphilgeps'").first().m

if W["start_id"]:
    start = int(W["start_id"])
elif max_id:
    start = max_id - int(W["lookback_ids"]) + 1
else:
    start = newest - int(W["first_run_ids"]) + 1

known = set()
if exists:
    known = {int(r.ref_id) for r in spark.sql(
        f"SELECT DISTINCT ref_id FROM {TABLE} WHERE source = 'mphilgeps' "
        f"AND cast(ref_id AS INT) >= {start}").collect()}
new_ids = [i for i in range(start, newest + 1) if i not in known][: int(W["max_new"])]

refresh_ids = []
if exists and int(W["max_refresh"]) > 0:
    manila_now = datetime.now(ZoneInfo("Asia/Manila")).replace(tzinfo=None, microsecond=0)
    still_open = (manila_now - timedelta(days=1)).isoformat(sep=" ")
    refresh_ids = [int(r.ref_id) for r in spark.sql(f"""
        SELECT ref_id FROM (
          SELECT ref_id, closing_at, scraped_at FROM {TABLE} WHERE source = 'mphilgeps'
          QUALIFY row_number() OVER (PARTITION BY notice_id ORDER BY version DESC) = 1)
        WHERE closing_at >= TIMESTAMP_NTZ'{still_open}'
          AND scraped_at < current_timestamp() - INTERVAL {int(W['refresh_after_hours'])} HOURS
        ORDER BY scraped_at
        LIMIT {int(W['max_refresh'])}""").collect()]
    refresh_ids = [i for i in refresh_ids if i not in set(new_ids)]

print(f"newest on Bulletin Board: {newest} | highest in table: {max_id}")
print(f"to fetch: {len(new_ids)} new numbers ({new_ids[0] if new_ids else '-'}..{new_ids[-1] if new_ids else '-'}), "
      f"{len(refresh_ids)} open notices to re-check")

# COMMAND ----------

stats = mphilgeps.Stats()
started = datetime.now(timezone.utc)
rows = list(client.notices(new_ids + refresh_ids, stats))
minutes = (datetime.now(timezone.utc) - started).total_seconds() / 60
print(f"{stats.scraped} notices fetched, {stats.unpublished} numbers not published, "
      f"{len(stats.failed)} failed, in {minutes:.1f} min")

# COMMAND ----------

# Save the raw scrape (bronze). Each run gets its own file; nothing is overwritten.
stamp = started.strftime("%Y%m%dT%H%M%SZ")
raw_path = f"{OUT_DIR}/{started:%Y-%m-%d}/scrape_{stamp}.json"
os.makedirs(os.path.dirname(raw_path), exist_ok=True)
with open(raw_path, "w", encoding="utf-8") as f:
    json.dump(rows, f, ensure_ascii=False)
print("saved", len(rows), "notices to", raw_path)

dbutils.jobs.taskValues.set(key="raw_path", value=raw_path)
dbutils.jobs.taskValues.set(key="scraped", value=stats.scraped)

# Fail loudly if the site was mostly unreachable; failed numbers are retried next run.
if stats.requested and len(stats.failed) > 0.2 * stats.requested:
    raise RuntimeError(f"{len(stats.failed)} of {stats.requested} notices failed, e.g. {stats.failed[:10]}")
