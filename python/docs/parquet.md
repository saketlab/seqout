---
description: "Query the seqout Parquet dump offline with DuckDB. Run SQL queries and download the tables."
---

# Parquet Backend

The Parquet backend queries local or remote metadata files with DuckDB.

Use the Parquet backend to:

-   Work offline with local copies of the tables.
-   Run large batch queries without API rate limits or network latency.
-   Write your own queries in SQL.

## Data sources

The backend reads from one source:

-   A remote URL (e.g., `https://seqout.org/data`). The backend queries the Parquet files over HTTP and downloads only the byte ranges that it needs.
-   A local directory (e.g., `/data/seqout`). The backend reads the tables from disk. This is the fastest source.

The default source is `https://seqout.org/data`. You can download one table file (such as `geo_series.parquet`) from this address with your browser, with `wget`, or with the `parquet download` command.

To host the Parquet dump on your own server, see [Host your own Parquet dump](#host-your-own-parquet-dump).

## Source selection order

The CLI uses the first source that it finds in this order:

1.  The `--source` option of the command, or the path after `--parquet`.
2.  The `SEQOUT_PARQUET_SOURCE` environment variable.
3.  The default source that `parquet set-source` saved.
4.  The public default source: `https://seqout.org/data`.

## Set the source in Python
 
In Python, the Parquet backend reads from `https://seqout.org/data`. To use a different source, pass `base_url` when you connect or call `set_source()`:

```python
from seqout import connect

# Set the source when connecting
with connect(backend="parquet", base_url="/data/seqout") as pq:
    dataset = pq.get("GSE169470")

# Or change it on an open client
with connect(backend="parquet") as pq:
    pq.set_source("https://example.org/seqout-data")
    dataset = pq.get("GSE169470")
```

## Configure a default source

To save a local directory or a remote URL as the default source, use `set-source`:

```bash
# Set a local directory
seqout parquet set-source /data/seqout

# Set a custom remote URL
seqout parquet set-source https://example.org/seqout-data
```

The Parquet commands that you run after this use the saved source.

## Download database tables

To query data offline, download the Parquet files to a local directory:

```bash
seqout parquet download /data/seqout
```

To download selected tables, use the `--files` argument:

```bash
seqout parquet download /data/seqout --files geo_series geo_samples
```

To see a progress bar, add the `--with-pbar` flag.

> [!WARNING]
> Download only the tables your analysis needs to limit transfers and disk use.

## Execute SQL queries

To run a SQL query on your Parquet source, use the `query` command. The CLI maps each table name in the query to its Parquet file:

```bash
seqout parquet query "SELECT COUNT(*) AS n FROM geo_series"
seqout parquet query "SELECT accession, title FROM sra_studies LIMIT 5"
```

Query options:

*   `--source`: Sets the Parquet source for this query only.
*   `--csv`: Prints the result as CSV.
*   `-n`, `--limit`: Sets the maximum number of rows to show (default is 50).

> [!CAUTION]
> Do not use a table name as a column alias. The query parser finds tables by their names in the text, so `SELECT COUNT(*) AS geo_series FROM geo_series` raises a parser error. Use an alias such as `AS n`.

## Query study details offline

To see a study, a sample, or an experiment offline, use the `parquet show` command:

```bash
seqout parquet show GSE12345 --samples
seqout parquet show SRP123456 --experiments
```

## Enable Parquet mode in standard commands

The `show`, `download`, `pmid`, `author`, and `convert` commands accept the `--parquet` flag. With the flag, the command reads the Parquet source and sends no request to the REST API:

```bash
# Query study samples using the default Parquet source
seqout show GSE12345 --parquet

# Map a GEO accession using a specific local Parquet directory
seqout gse-to-srp GSE12345 --parquet /data/seqout

# Resolve a publication using Parquet
seqout pmid 34764296 --parquet
```

The `--parquet` flag follows the source selection order. A path after the flag is the source for that command only.

## Host your own Parquet dump

You can host the Parquet dump on any HTTP server that supports range requests (e.g., Nginx, Apache, AWS S3, or Google Cloud Storage).

After the upload, give the URL to your client:

```bash
seqout parquet set-source https://my-server.example.org/seqout
```

## Query performance

To apply a filter, the Parquet backend scans the column. The tables have no index and are not sorted by the common lookup keys, so a query over HTTP can be slow.

For large or repeated queries, download the Parquet tables first. Queries on local files are faster than queries over HTTP.
