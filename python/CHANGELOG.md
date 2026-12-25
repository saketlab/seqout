# Changelog

## 0.3.1

### Added

- The client reads every matrix in a `.tar.gz`. `counts.manifest(expand_tar=True)` lists them.
- `sample=` also takes a DataFrame or a function.
- Multi-sample cell tables join unfiltered droplet matrices. Sample tables join by sample ID. `annotated_only=True` keeps only the annotated cells.
- The client checks archives for truncation. A unit that fails to read raises unless `skip_failed=True`.
- `combine_audit()` compares the features, metadata columns and matrix scales of units. Combined objects carry the report in `uns["seqout_combine_report"]`.
- `gene_provenance()` gives the source of each sample's gene names.
- `counts.count_data()` returns counts with aligned sample and feature DataFrames. `counts.deseq2()` makes a PyDESeq2 `DeseqDataSet`, and `counts.edger()` makes an edgePython `DGEList`.

## 0.3.0

### Added

- `seqout counts ACC -o FILE.h5ad` writes the counts as AnnData, and `-o FILE.rds` writes a Seurat object through the R package.
- `seqout metadata`, `enrichment`, `pentimento`, `fastqs`, `collection` and `similar` print or save tables. `-o FILE` also writes `.xlsx`, `.parquet` and `.rds`.
- `seqout search` adds `--single-cell`, `--microbes`, `--long-read` and `--nl`.
- `sq.search_nl()` searches with one English sentence. `sq.search()` and `sample_search()` filter on single-cell evidence and on microbe screening.
- `sq.match_ontology()` matches free-text labels (`"CD14 Mono"`) to ontology terms. `search_ontology()` and `ontology_descendants()` find terms.
- `sq.similar()`, `sq.convert()`, `sq.tissue_microbes()`, `sq.list_sample_values()`, `sq.search_investigators()` and `sq.last_updated()`.
- `Dataset` adds `sample_table`, `fastqs`, `single_cell` and `similar`, and accepts BioProject (`PRJ*`) accessions.
- `SeqoutListCounts` accepts ArrayExpress (`E-MTAB-*`) and DDBJ GEA (`E-GEAD-*`) experiments.
- `pool_counts()` reads several studies into one AnnData. `counts.modalities()` reads a multimodal study into one AnnData per modality.
- `neighbor_agreement()` gives the share of neighbouring cells that have the same label.
- The client reads `.loom`, `.h5mu`, NanoString `.RCC`, `.RData`, BD Rhapsody and featureCounts tables, and zipped matrix directories. The `.rds` reader needs no R.
- SpaceRanger coordinates and images go into `obsm["spatial"]` and `uns["spatial"]`.
- `counts.fragments(download=True)` builds a missing `.tbi` index (the `atac` extra) and adds `cells`, the deposited per-cell table.
- Downloads use `aria2c` or `axel` when one is on the `PATH`. `seqout install-aria2c` installs a pinned `aria2c`.

### Changed

- Features take gene names by default. `gene_names=False` keeps the IDs.
- The `counts` extra needs anndata 0.13 or later.
- Downloads try FTP before HTTPS on `ftp.ncbi.nlm.nih.gov`, and use at most 8 connections.
- `longread_projects(is_single_cell=...)` replaces `single_cell=`.

### Removed

- The `has_viral_reads` and `has_bacterial_reads` filters and fields. Use the `microbe` filters.

## 0.2.8

### Added

- `SeqoutListCounts(...).fragments()` fetches the ATAC fragments files of a study.
- `sample=` accepts a list in `matrices()`, `anndata()`, `raw()` and `fragments()`.

### Changed

- A one-column bulk unit is named for its GSM. `obs["label"]` keeps the column name of the submitter.
- The client matches series-level matrix columns to GSMs by sample title, description
  or a characteristic before it joins metadata. Without a one-to-one match, it
  skips the join and gives a warning.

### Fixed

- The counts header keeps sample ids (`key 0869 0872`).
- An Agilent Feature Extraction microarray file raises an error that names the format.
- `get(...).enriched` reads GSA projects when the title is null.

## 0.2.7 (2026-10-09)

- First release on PyPI.
