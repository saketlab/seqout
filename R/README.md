# seqout <img src="man/figures/logo.svg" align="right" height="120" alt="seqout logo" />

Search and retrieve public sequencing studies from [seqout.org](https://seqout.org). Browse collections of single-cell, spatial, perturbation and long-read studies.
Read count matrices directly into Seurat, SingleCellExperiment or AnnData.

`seqout` can repair outdated and Excel-mangled gene names, estimate each sample's sex from expression with [SexSeek](https://github.com/saketlab/sexseek), and map free-text labels such as cell types, tissues and diseases to ontology terms.

## Installation

`seqout` is available as a [CRAN package](https://cran.r-project.org/web/packages/seqout/index.html). 

```R
install.packages("seqout")
```
Getting started with the `seqout` R package is straightforward:

## Usage

```r
library(seqout)

SeqoutSearch("liver cancer scRNA", db = "geo")

d <- SeqoutGet("GSE151530")
d$meta$title
d$samples
d$pubs
```

`SeqoutGet()` takes any accession and resolves the rest itself. Each field
makes its request the first time you read it, and it keeps the answer.

## Two backends

| Backend | How it works | When to use it |
| --- | --- | --- |
| REST API (default) | It calls the seqout.org web API. | Normal use. |
| Parquet | It reads Parquet data dumps with DuckDB. | Offline or local use, SQL, and large batch jobs. |

The REST API needs no connection setup.

Select the Parquet backend with `SeqoutConnect()`. Use SQL for a filter or a
count over the full index:

```r
con <- SeqoutConnect("parquet")

Query("
  SELECT dominant_scientific_name AS organism, count(*) AS n
  FROM unified_metadata
  WHERE n_samples >= 10
  GROUP BY organism ORDER BY n DESC LIMIT 10
", con = con)

SeqoutDefault(con) # or make it the default for the session
```

## From a GEO accession to a counts matrix

Supplementary files are grouped into units that read as one matrix: a 10x triplet, a
CellRanger `.h5`, an `.h5ad`, an `.rds` or a table. `SeqoutListCounts()` lists them and
downloads nothing.

```r
counts <- SeqoutListCounts("GSE297547")
counts
obj <- Seqout2Seurat(counts, sample = "GSM8994520")
```

## Downloads

```r
# accession first, then the directory to write into
DownloadSupplementary("GSE168652", "GSE168652") # the processed files
DownloadRuns("SRR12012336", "SRR12012336")      # the reads
DownloadBAMs("ERP117016", "ERP117016")          # the submitted alignments
```

## Next

- [Getting started](articles/getting-started.html)
- [Search](articles/search.html)
- [Metadata](articles/metadata.html)
- [Counts](articles/counts.html)
- [Downloads](articles/downloads.html)
- [Function reference](reference/index.html)
- [Python client](https://seqout.org/cli/python/) for the same data
