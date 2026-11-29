---
description: "Python library and command-line client for seqout.org: query and download metadata from GEO, SRA, ENA, DDBJ, ArrayExpress, GEA, and GSA."
---

# Home

`seqout` is a Python client for [seqout.org](https://seqout.org). It can search and download datasets from seven public genomic archives: GEO, SRA, ENA, DRA, GEA, GSA & ArrayExpress.


The package has two parts: a CLI tool and a library for your scripts.

To install it, see [Installation](installation.md).

## Choose a backend

The package has two backends:

| Backend | Mechanism | Best Use Cases |
| --- | --- | --- |
| API (default) | Queries the `seqout.org` REST API over HTTP. | Queries on the live index. |
| Parquet | Queries the published Parquet dump with DuckDB. | Offline work, large batch queries, and SQL. |

The Parquet backend runs queries on your computer and sends no requests to the [REST API](https://seqout.org/api-docs). It reads the files from a local directory or a remote static server. See [Parquet backend](parquet.md).

## Quick start

### Query from the command line

Search for GEO datasets that match a query string:

```bash
seqout search "lung cancer single cell" --db geo
```

### Query in Python

The same search in Python:

```python
from seqout import connect

with connect() as sq:
    results = sq.search("lung cancer single cell", db="geo")
    for r in results:
        print(r.accession, r.title)
```

### View dataset details

On the CLI, use the `show` command:

```bash
seqout show GSE168652
```
In Python, pass the accession to `get`:

```python
with connect() as sq:
    dataset = sq.get("GSE168652")
    print(f"Title: {dataset.meta.title}")
    print(f"Samples: {len(dataset.samples)}")
    print(f"Runs: {len(dataset.runs)}")
```

`seqout` finds the archive from the accession, so the same call works for every archive.

## Next steps

* [Installation](installation.md): install the library, CLI, and optional components.
* [Command-Line Interface](cli.md): CLI commands and flags.
* [Python Library](library.md): metadata queries and downloads from Python.
* [Parquet Backend](parquet.md): offline SQL queries on Parquet database dumps.
* [API Reference](reference/index.md): public functions, classes, and models.
