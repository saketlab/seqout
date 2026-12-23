---
description: "Python library and command-line client for seqout.org: query and download metadata from GEO, SRA, ENA, DDBJ, ArrayExpress, GEA, and GSA."
---

# Home

Search and retrieve public sequencing studies from [seqout.org](https://seqout.org). Browse collections of single-cell, spatial, perturbation and long-read studies.
Read count matrices directly into AnnData, and map free-text labels such as cell types, tissues and diseases to ontology terms.

`seqout` can be used either as a CLI tool or a Python library.

## Choose a backend

The package can use two backends:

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

## Citation

If you have found Seqout helpful for your research, please cite our paper [Assembling harmonised and read-verified cohorts across public sequencing archives](https://www.biorxiv.org/content/early/2026/12/22/2026.12.18.775314) with the following:

```bib
@article{MukherjeeSeqout2026,
    author = {Mukherjee, Aniruddha and Reddy, Mukesh and Choudhary, Saket},
    title = {Assembling harmonised and read-verified cohorts across public sequencing archives},
    elocation-id = {2026.12.18.775314},
    year = {2026},
    doi = {10.64898/2026.12.18.775314},
    publisher = {Cold Spring Harbor Laboratory},
    URL = {https://www.biorxiv.org/content/early/2026/12/22/2026.12.18.775314},
    eprint = {https://www.biorxiv.org/content/early/2026/12/22/2026.12.18.775314.full.pdf},
    journal = {bioRxiv}
}
```
