# seqout (Python Client & CLI)

A Python client library and command-line interface (CLI) for [seqout.org](https://seqout.org). It searches genomics study metadata across GEO, SRA, ENA, DDBJ, ArrayExpress, GEA, and GSA. It also downloads metadata, raw reads, and processed counts matrices.

Requires Python 3.13 or newer.

## Installation

```bash
pip install seqout            # library + CLI
pip install "seqout[counts]"  # also read GEO supplementary files as counts matrices
```

As a standalone CLI, or as a project dependency, with `uv`:

```bash
uv tool install seqout
uvx seqout --help             # run once without installing
uv add "seqout[counts]"
```

The development version installs from GitHub:

```bash
pip install "seqout @ git+https://github.com/saketlab/seqout.git#subdirectory=python"
```

## Quick start

### Query from the command line

Search for datasets, show one study, and download its supplementary files:

```bash
# Search for GEO single-cell lung cancer studies, sorted by citations
seqout search "lung cancer single cell" --db geo --sort citations --max 5

# Show detailed metadata for a study
seqout show GSE149312

# Download processed supplementary files
seqout download GSE149312 --supplementary
```

### Query in Python

Open a connection with `connect()`:

```python
from seqout import connect

with connect() as sq:
    dataset = sq.get("GSE149312")
    print(f"Title: {dataset.meta.title}")
    print(f"Samples: {len(dataset.samples)}")
    print(f"Runs: {len(dataset.runs)}")
```

A `Dataset` is lazy. It fetches a field from the API the first time you read it and caches the result. It also follows links between archives: a GEO series gives the runs of its SRA study.

### Parse processed single-cell matrices

`SeqoutListCounts` reads supplementary files into cell-by-gene matrices and joins the harmonised sample metadata. It needs the `counts` extra:

```python
from seqout import SeqoutListCounts

# Query the file manifest without downloading the files
counts = SeqoutListCounts(gse="GSE297547")
print(counts.manifest())

# Download and parse a specific sample unit into a CountMatrix (or anndata() for AnnData)
matrix = counts.matrix(sample="GSM8994520")
adata = counts.anndata(sample="GSM8994520")

# Access the harmonised experimental design table
print(counts.design)
```

## Command reference summary

For the complete options list, run `seqout --help` or `seqout <command> --help`.

### Explore metadata

| Command | Action |
| --- | --- |
| `seqout search [query]` | Search for studies with free text, an English sentence (`--nl`), or metadata filters. |
| `seqout show <accession>` | Display study-level tables or detailed sample attributes. |
| `seqout metadata <accession>` | Print or save the submitted sample metadata. `--enriched` and `--pentimento` add columns. |
| `seqout enrichment <accession>` | Print or save the harmonised sample metadata. |
| `seqout pentimento <accession>` | Print or save the read-derived calls of each sample. |
| `seqout similar <accession>` | List nearest-neighbour studies in embedding space. |
| `seqout collection <view>` | Browse corpus-wide collections (`single-cell`, `spatial`, `perturbation`, `longread`, `disease`, `tissue`, `country`). |
| `seqout pmid <pmid\|doi>` | Retrieve all datasets linked to a publication PMID or DOI. |
| `seqout author <name>` | Retrieve all datasets linked to an author. |

### Download files

| Command | Action |
| --- | --- |
| `seqout download <accession>` | Download study metadata as a JSON file and a CSV file. |
| `seqout download <accession> --supplementary` | Download study-level supplementary files. |
| `seqout download <accession> --sample-supplementary` | Download per-sample supplementary files. |
| `seqout download <accession> --fastq` | Download raw sequencing reads (supports `--sra`, `--sra-lite`). |
| `seqout fastqs <accession>` | List the FASTQ files of a study, or download them with `-o DIR`. |
| `seqout bams <accession>` | List the submitted BAM files of a study, or download them with `-o DIR`. |
| `seqout counts <accession> -o FILE` | Write counts and metadata as AnnData (`.h5ad`) or Seurat (`.rds`). |

### Map accessions

| Command | Action |
| --- | --- |
| `seqout convert <accession>... --to <kind>` | Map accessions to other types (e.g., `study`, `sample`, `run`). |
| `seqout gse-to-srp <accession>...` | Convert GEO Series accessions to SRA Study accessions. |

### Offline SQL queries (Parquet backend)

| Command | Action |
| --- | --- |
| `seqout parquet download <dir>` | Download the published database Parquet files to a directory. |
| `seqout parquet query "<sql>"` | Run SQL queries on the Parquet files with DuckDB. |
| `seqout parquet show <accession>` | Inspect studies, samples, or experiments offline. |
| `seqout parquet set-source <url\|dir>` | Save a default local or remote source directory. |

To run the other commands offline, add the `--parquet` flag (e.g., `seqout show GSE12345 --parquet`).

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
