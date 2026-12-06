---
description: "Common CLI commands: search, collections, ontology lookup, metadata, downloads, BAMs, accession conversion, and offline Parquet queries."
---

# Command-Line Examples

Here, we collect common tasks with the `seqout` command. Add `--help` to any command to list its options.

## Search the database

```bash
# Full-text search for lung cancer single-cell datasets
seqout search "lung cancer single cell"

# Filter by organism, archive, and date range, with no query text
seqout search --organism "Homo sapiens" --db geo -d 2020:2023

# Filter by library strategy and platform, cap the results, and export (.csv, .tsv, .json, .xlsx, .parquet, or .rds)
seqout search "atac-seq" --db sra -S ATAC-seq -P ILLUMINA -m 50 -o hits.parquet

# Run a structured boolean query, disable synonym expansion, exclude one ontology, or match case
seqout search '("aging" OR "aged") (gut OR colon) immun*'
seqout search "spinal muscular atrophy" --no-expand
seqout search "spinal muscular atrophy" --exclude-ontology MeSH
seqout search LINE --case-sensitive

# Keep single-cell studies, or studies with a microbe detection
seqout search pbmc --single-cell
seqout search "HPV cervical" --microbes found
```

## Browse corpus-wide collections

```bash
# List single-cell studies with kidney samples and deposited counts matrices
seqout collection single-cell -f tissue=kidney -f has_matrix=true

# Print valid filter names and study counts for a collection view
seqout collection spatial --facets

# Export all Xenium spatial studies, or list a country, disease, or tissue collection
seqout collection spatial -f platform=Xenium -n 0 -o xenium.csv
seqout collection country IN -f is_single_cell=true
seqout collection disease rare -f organism="Homo sapiens" -n 50
seqout collection tissue liver -f organism="Homo sapiens" -n 50
```

## Look up ontology terms

```bash
# Inspect CURIEs, synonyms, and child terms in the ontology graph
seqout onto liver hpv16 "breast cancer"

# Fetch only top-level identifiers with no child terms
seqout onto masld --no-children --hops 1
```

## Inspect study and harmonised sample metadata

Some commands in this section read the calls of Pentimento, Seqout's read-based annotation, which infers sample characteristics and microbial content directly from the sequencing reads.

```bash
# View sample or experiment metadata for a project or sample accession
seqout show GSE168652
seqout show GSM5155196
seqout show SRP310139

# Fetch seqout.org's pre-computed harmonised sample labels
seqout --enriched GSE168652

# Normalise free-text sample metadata locally with a language model
seqout --norm GSE168652

# Save one full table of a study: submitted metadata, harmonised labels, or Pentimento calls
seqout metadata GSE168652 -o samples.csv
seqout enrichment GSE168652 -o enriched.tsv
seqout pentimento GSE297547 -o calls.json

# Add the harmonised fields and the read-derived calls to the submitted metadata
seqout metadata GSE297547 --enriched --pentimento -o samples.csv
```

## Read counts into AnnData or Seurat

```bash
# List the readable units of a study; nothing is downloaded
seqout counts GSE297547

# Write one sample as AnnData, or as a Seurat object (needs R)
seqout counts GSE297547 -s GSM8994520 -o pbmc.h5ad
seqout counts GSM8994520 -o pbmc.rds

# Keep the raw feature identifiers
seqout counts GSM8994520 --no-gene-names -o pbmc.h5ad
```

## Download files and alignments

```bash
# Install a pinned static aria2c binary for multi-connection downloads
seqout install-aria2c

# Download study metadata as a JSON file and a CSV file
seqout download GSE168652

# Download raw reads in FASTQ, full SRA, or SRA Lite format
seqout download SRP150719 --fastq -o ./fq
seqout download SRP267291 --sra -o ./sra
seqout download SRR13711483 --sra-lite

# List the FASTQ files of a study with URLs and checksums, or download them
seqout fastqs SRP150719 --save-to fastqs.tsv
seqout fastqs SRP150719 -o ./fq

# Download study-level or per-sample supplementary files
seqout download GSE168652 --supplementary
seqout download GSE114725 --sample-supplementary

# Inspect or download submitted BAM alignments (and export manifests including requester-pays S3 URLs)
seqout bams ERP117016
seqout bams ERP117016 -o ./bams
seqout bams SRP071083 --save-to bams.csv
```

## Map accessions

```bash
# Map a GEO series accession to its SRA study accession
seqout gse-to-srp GSE168652

# Map a run accession to its SRA study accession
seqout srr-to-srp SRR13711483

# Map an SRA study to GEO sample accessions using the generic converter
seqout convert SRP310139 --to gsm

# Map an SRA study accession to its PMID citation
seqout srp-to-pmid SRP310139
```

## Search by publication and author

```bash
# Find datasets associated with a PMID or DOI
seqout pmid 34764296
seqout pmid 10.1038/ng.2214

# Find datasets associated with a specific researcher
seqout author "Aviv Regev"
```

## Query the Parquet backend

```bash
# Run SQL queries against remote Parquet files without downloading them
seqout parquet query "SELECT COUNT(*) AS n FROM geo_series"

# Download the database Parquet tables to a local directory and save it as the default source
seqout parquet download /data/seqout
seqout parquet set-source /data/seqout

# Run other commands on the Parquet source in place of the API
seqout show GSE168652 --parquet
seqout gse-to-srp GSE168652 --parquet /data/seqout
```

To set the Parquet source, see [Parquet Backend](../parquet.md).
