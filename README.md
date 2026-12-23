<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://seqout.org/logo-dark.webp">
    <source media="(prefers-color-scheme: light)" srcset="https://seqout.org/logo-light.webp">
    <img src="https://seqout.org/logo-light.webp" height="72" alt="Seqout">
  </picture>
</div>

<p align="center">
  <img src="https://img.shields.io/badge/license-BSD--3--Clause-blue" alt="License">
  <img src="https://img.shields.io/github/actions/workflow/status/saketlab/seqout/docs-deploy.yml" alt="Build Status">
  <img src="https://img.shields.io/github/last-commit/saketlab/seqout" alt="Last Commit">
</p>
<p align="center">
  <a href="https://seqout.org/"><img src="https://img.shields.io/badge/seqout.org-276DC3?logo=googlechrome&logoColor=white" alt="seqout.org" height="28" style="border:0;vertical-align:middle"></a>
  <a href="https://seqout.org/cli/R/"><img src="https://img.shields.io/badge/R%20package-276DC3?logo=r&logoColor=white" alt="R package" height="28" style="border:0;vertical-align:middle"></a>
  <a href="https://seqout.org/cli/python/"><img src="https://img.shields.io/badge/Python%20client-276DC3?logo=python&logoColor=white" alt="Python client" height="28" style="border:0;vertical-align:middle"></a>
  <a href="https://seqout.org/cli/"><img src="https://img.shields.io/badge/CLI-276DC3?logo=gnometerminal&logoColor=white" alt="CLI" height="28" style="border:0;vertical-align:middle"></a>
  <a href="https://seqout.org/mcp/"><img src="https://img.shields.io/badge/MCP-276DC3?logo=modelcontextprotocol&logoColor=white" alt="MCP" height="28" style="border:0;vertical-align:middle"></a>
</p>

<p align="center">
  <a href="https://claude.ai/directory/seqout"><img src="https://img.shields.io/badge/Available_on-Claude-D97757?style=flat&logo=claude&logoColor=white" alt="Available on Claude" height="28" style="border:0;vertical-align:middle"></a>
  <a href="https://pypi.org/project/seqout/"><img src="https://img.shields.io/pypi/v/seqout?style=flat&logo=pypi&logoColor=white" alt="PyPI" height="28" style="border:0;vertical-align:middle"></a>
  <a href="https://cran.r-project.org/package=seqout"><img src="https://img.shields.io/cran/v/seqout?style=flat&logo=R&logoColor=white&color=276DC3" alt="CRAN" height="28" style="border:0;vertical-align:middle"></a>
</p>

Clients for [seqout.org](https://seqout.org), which aggregates study metadata from
GEO, SRA, ENA, DDBJ, ArrayExpress, GEA and GSA. 

Seqout searches every database, resolves an accession to its records in every archive, gives harmonised sample metadata, and reads GEO supplementary files as counts matrices.

## CLI

Install with `uv`:

```bash
uv tool install seqout
```

or with `pipx`:

```bash
pipx install seqout
```
Use the CLI to search, download data and look up similar datasets.

```bash
seqout search "liver cancer scRNA" --organism "Homo sapiens"
seqout show GSE151530
seqout similar GSE151530
seqout download GSE151530
seqout metadata GSE151530 --enriched -o samples.csv
seqout counts GSE297547 -s GSM8994520 -o pbmc.h5ad
```
Learn more about the CLI here: [https://seqout.org/cli/python/cli](https://seqout.org/cli/python/cli/) 

## Python client

Install the Python package with `uv` or `pip`.

```bash
uv add seqout

pip install seqout
```

To use in your scripts:

```python
from seqout import connect

sq = connect()
sq.search("liver cancer scRNA", organism="Homo sapiens")
sq.get("GSE151530").samples
```

Learn more here: [seqout.org/cli/python](https://seqout.org/cli/python/)

## R package

`seqout` is available as a [CRAN package](https://cran.r-project.org/web/packages/seqout/index.html). 

```R
install.packages("seqout")
```
Fetch a study, search, or query the Parquet dump:

```r
library(seqout)

dataset <- SeqoutGet("GSE151530")
samples <- dataset$samples

results <- SeqoutSearch("liver cancer scRNA", organism = "Homo sapiens")

# Opt in to Parquet for SQL over the whole database
con <- SeqoutConnect("parquet")
Query("SELECT count(*) FROM unified_metadata WHERE n_samples >= 10", con = con)
```
Learn more here: [seqout.org/cli/R](https://seqout.org/cli/R/)

## From a GEO accession to a single-cell matrix

The Python and R clients fetch counts, cell-level metadata, and sample-level metadata from one accession.

Supplementary files are grouped into units that read as one matrix: a 10x triplet,
a CellRanger `.h5`, an `.h5ad`, an `.rds` or a table. The manifest resolves them
and downloads nothing.

```python
from seqout import SeqoutListCounts

counts = SeqoutListCounts("GSE297547")
counts.manifest()                        # units found, nothing downloaded yet
m = counts.matrix(sample="GSM8994520")   # cells x genes (CountMatrix), obs carries the donor
adata = counts.anndata()                 # every sample, concatenated into AnnData
counts.design                            # sample-level covariates
```

```r
counts <- SeqoutListCounts("GSE297547")
SeqoutUnits(counts)                       # units found, nothing downloaded yet
obj <- Seqout2Seurat(counts, sample = "GSM8994520") # Seurat object, obs as meta.data
CountsSamples(counts, min_cell_count = 1000)
```

## Issues and Support

Report a bug or request a feature in [GitHub Issues](https://github.com/saketlab/seqout/issues).

## License

[BSD-3-Clause license](python/LICENSE)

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
