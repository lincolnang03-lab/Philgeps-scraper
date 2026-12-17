# Databricks notebook source
# MAGIC %md
# MAGIC # PhilGEPS notices → Vector Search index
# MAGIC
# MAGIC One row per notice (no chunking). The **description** is the only embedded text, with the
# MAGIC notice's name, value (approved budget) and closing date put in front of it. Every other
# MAGIC field is stored as **metadata**: it comes back with each result and can be used in filters.
# MAGIC
# MAGIC Steps:
# MAGIC 1. Read `notices.json` from a Unity Catalog volume
# MAGIC 2. Build the text to embed, and clean up types (dates, numbers)
# MAGIC 3. Save it as a Delta table with Change Data Feed on (Vector Search syncs from it)
# MAGIC 4. Create a Vector Search endpoint and a Delta Sync index that embeds the text for us
# MAGIC 5. Search it

# COMMAND ----------

# MAGIC %pip install -U databricks-vectorsearch

# COMMAND ----------

dbutils.library.restartPython()

# COMMAND ----------

# Where things live. Change these in the widgets at the top of the notebook.
dbutils.widgets.text("catalog", "workspace", "Catalog")
dbutils.widgets.text("schema", "default", "Schema")
dbutils.widgets.text("volume", "philgeps", "Volume holding notices.json")
dbutils.widgets.text("file", "notices.json", "File name")
dbutils.widgets.text("endpoint", "philgeps-vs", "Vector Search endpoint")
dbutils.widgets.text("embedding_model", "databricks-gte-large-en", "Embedding model endpoint")

CATALOG = dbutils.widgets.get("catalog")
SCHEMA = dbutils.widgets.get("schema")
VOLUME = dbutils.widgets.get("volume")
FILE = dbutils.widgets.get("file")
ENDPOINT = dbutils.widgets.get("endpoint")
EMBEDDING_MODEL = dbutils.widgets.get("embedding_model")

VOLUME_PATH = f"/Volumes/{CATALOG}/{SCHEMA}/{VOLUME}"
SOURCE_TABLE = f"{CATALOG}.{SCHEMA}.philgeps_notices"
INDEX_NAME = f"{CATALOG}.{SCHEMA}.philgeps_notices_index"

# COMMAND ----------

# MAGIC %md
# MAGIC ## 1. Read the data from the volume
# MAGIC
# MAGIC A volume is a folder of files in Unity Catalog. Its path is always
# MAGIC `/Volumes/<catalog>/<schema>/<volume>/<file>`, and Spark, `dbutils.fs` and plain Python `open()`
# MAGIC can all read it.

# COMMAND ----------

display(dbutils.fs.ls(VOLUME_PATH))  # check the file is where we think it is

# COMMAND ----------

# notices.json is one JSON array spread over many lines, so multiLine is needed.
raw = spark.read.option("multiLine", "true").json(f"{VOLUME_PATH}/{FILE}")
print(raw.count(), "notices")
raw.printSchema()

# COMMAND ----------

# MAGIC %md
# MAGIC ## 2. Build the text to embed
# MAGIC
# MAGIC ```
# MAGIC Name: <title>
# MAGIC Value: PHP <approved budget>
# MAGIC Closing date: <closing date and time>
# MAGIC
# MAGIC <description>
# MAGIC ```
# MAGIC
# MAGIC The description used is `description_clean`: the original with the standard bidding-template
# MAGIC sentences removed and cut to at most 6,000 characters (see `philgeps/clean.py`). Template text
# MAGIC is the same in every notice, so leaving it in makes all notices look alike to the search.
# MAGIC Older copies of `notices.json` without that field fall back to the full `description`.
# MAGIC
# MAGIC PhilGEPS dates are day/month/year (`09/12/2026` is 9 December 2026). They are parsed into real
# MAGIC dates so metadata filters like "closing after today" work.
# MAGIC
# MAGIC The embedding model reads a limited amount of text (GTE-large: 8,192 tokens). `MAX_CHARS` is a
# MAGIC safety cap for the fallback case; `embed_truncated` marks any row it cut.

# COMMAND ----------

from pyspark.sql import functions as F

MAX_CHARS = 24_000  # roughly 6-8k tokens; keeps every row inside the model's limit

closing_at = F.expr("try_to_timestamp(closing_datetime, 'dd/MM/yyyy h:mm a')")

header = F.concat_ws(
    "\n",
    F.concat(F.lit("Name: "), F.coalesce(F.col("title"), F.lit(""))),
    F.concat(F.lit("Value: PHP "), F.coalesce(F.format_number("approved_budget", 2), F.lit("not stated"))),
    F.concat(
        F.lit("Closing date: "),
        F.coalesce(F.date_format(closing_at, "d MMMM yyyy, h:mm a"), F.col("closing_datetime"), F.lit("not stated")),
    ),
)
description = (
    F.coalesce(F.col("description_clean"), F.col("description"))
    if "description_clean" in raw.columns else F.col("description")
)
full_text = F.concat_ws("\n\n", header, F.coalesce(description, F.lit("")))

notices = (
    raw
    .withColumn("embedding_text", F.substring(full_text, 1, MAX_CHARS))
    .withColumn("embed_truncated", F.length(full_text) > MAX_CHARS)
    # Typed copies of the date fields, for filtering. The original strings are kept too.
    .withColumn("closing_at", closing_at)
    .withColumn("publish_on", F.expr("try_to_date(publish_date, 'dd/MM/yyyy')"))
    .withColumn("created_on", F.expr("try_to_date(date_created, 'dd/MM/yyyy')"))
    .withColumn("last_updated_at", F.expr("try_to_timestamp(last_updated, 'dd/MM/yyyy h:mm a')"))
    .withColumn("approved_budget", F.col("approved_budget").cast("double"))
    .withColumn("bid_supplements", F.col("bid_supplements").cast("int"))
    .withColumn("document_requests", F.col("document_requests").cast("int"))
    .withColumn("client_agency", F.col("client_agency").cast("string"))  # empty in every row today
    # The description now lives inside embedding_text, so it is not kept as separate metadata.
    .drop("description", "description_clean")
)

display(notices.select("ref_id", "title", "closing_at", "embed_truncated", "embedding_text").limit(5))
print("Truncated rows:", notices.filter("embed_truncated").count())

# COMMAND ----------

# MAGIC %md
# MAGIC ## 3. Save as a Delta table
# MAGIC
# MAGIC A Delta Sync index reads its source table's Change Data Feed, so that has to be on.

# COMMAND ----------

(
    notices.write.mode("overwrite")
    .option("overwriteSchema", "true")
    .saveAsTable(SOURCE_TABLE)
)
spark.sql(f"ALTER TABLE {SOURCE_TABLE} SET TBLPROPERTIES (delta.enableChangeDataFeed = true)")
display(spark.table(SOURCE_TABLE).limit(5))

# COMMAND ----------

# MAGIC %md
# MAGIC ## 4. Create the endpoint and the index
# MAGIC
# MAGIC - The **endpoint** is the compute that serves searches. One endpoint can hold many indexes.
# MAGIC   Creating it takes several minutes the first time.
# MAGIC - The **index** is a *Delta Sync* index with *managed embeddings*: Databricks calls the
# MAGIC   embedding model on `embedding_text` for every row and keeps the index in step with the table.
# MAGIC   All other columns are synced as metadata.
# MAGIC - `TRIGGERED` means it only re-syncs when told to (`index.sync()`), which is cheaper than
# MAGIC   `CONTINUOUS` for data that changes once a scrape.

# COMMAND ----------

from databricks.vector_search.client import VectorSearchClient

vsc = VectorSearchClient()

endpoints = [e["name"] for e in vsc.list_endpoints().get("endpoints", [])]
if ENDPOINT not in endpoints:
    vsc.create_endpoint_and_wait(name=ENDPOINT, endpoint_type="STANDARD")
print("Endpoint ready:", ENDPOINT)

# COMMAND ----------

existing = [i["name"] for i in vsc.list_indexes(ENDPOINT).get("vector_indexes", [])]

if INDEX_NAME in existing:
    index = vsc.get_index(endpoint_name=ENDPOINT, index_name=INDEX_NAME)
    index.sync()  # pick up the table we just rewrote
    print("Index exists; sync started")
else:
    index = vsc.create_delta_sync_index_and_wait(
        endpoint_name=ENDPOINT,
        index_name=INDEX_NAME,
        source_table_name=SOURCE_TABLE,
        primary_key="ref_id",                     # one row per notice
        pipeline_type="TRIGGERED",
        embedding_source_column="embedding_text",  # the only embedded column
        embedding_model_endpoint_name=EMBEDDING_MODEL,
    )
    print("Index created")

index.describe()

# COMMAND ----------

# MAGIC %md
# MAGIC ## 5. Search
# MAGIC
# MAGIC `query_text` is embedded with the same model and compared against every notice. `filters`
# MAGIC narrow the results using metadata before ranking, which is something a plain keyword search
# MAGIC in a normal database can't combine with "similar meaning".
# MAGIC
# MAGIC Filter keys are a column name, optionally followed by an operator:
# MAGIC `{"region": "NCR"}`, `{"approved_budget >=": 5_000_000}`, `{"sector NOT": "Construction & Infrastructure"}`,
# MAGIC `{"region": ["NCR", "Region III - Central Luzon"]}` (any of these).

# COMMAND ----------

import pandas as pd

RESULT_COLUMNS = [
    "ref_id", "title", "procuring_entity", "approved_budget", "closing_at",
    "region", "sector", "classification", "url",
]


def search(query, filters=None, k=5):
    res = index.similarity_search(
        query_text=query,
        columns=RESULT_COLUMNS,
        filters=filters or {},
        num_results=k,
    )
    cols = [c["name"] for c in res["manifest"]["columns"]]  # RESULT_COLUMNS + "score"
    return pd.DataFrame(res["result"].get("data_array", []), columns=cols)


display(search("hospital medical supplies and laboratory reagents"))

# COMMAND ----------

display(search(
    "road concreting and drainage",
    filters={"approved_budget >=": 10_000_000, "region": ["Region VII - Central Visayas", "Region VIII - Eastern Visayas"]},
))
