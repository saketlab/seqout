# Changelog

## 0.3.0

### Added

Command line:

- `seqout counts ACC -o FILE.h5ad` writes the counts and their metadata as AnnData. `-o FILE.rds` writes a Seurat object through the R package. `--gene-names` names the features by gene name.
- `seqout metadata`, `enrichment`, `pentimento` and `fastqs` print or save one table of a study. `seqout metadata --enriched --pentimento` joins the three sample tables.
- `seqout collection VIEW [KEY]` lists the studies of a collection. `-f NAME=VALUE` adds a filter, and `--facets` prints the permitted values.
- `seqout similar ACC` finds the studies nearest to a study.
- `seqout search` adds `--single-cell`, `--microbes found|none`, `--long-read` and `--nl`.
- `-o FILE` also writes `.xlsx`, `.parquet` and `.rds`. `.xlsx` needs the `excel` extra.
- `seqout download ACC` also writes the samples as `ACC.csv`.
- `seqout install-aria2c` installs a pinned `aria2c`.

Search and metadata:

- `sq.search()` accepts `single_cell=True` and `microbes="found"` or `"none"`. `sq.search_nl(text)` searches with one English sentence.
- `sq.similar()`, `sq.convert()`, `sq.tissue_microbes()`, `sq.list_sample_values()`, `sq.search_investigators()` and `sq.last_updated()`.
- `sq.match_ontology()` matches free-text labels (`"CD14 Mono"`) to ontology terms. `search_ontology()` finds terms by name, `map_to_ontology(fuzzy=True)` maps a column, and `ontology_descendants()` lists the identifiers below a term.
- `Dataset` adds `sample_table`, `fastqs`, `single_cell` and `similar`.
- `sample_search()` accepts `single_cell`, `microbe_tier` and `microbe_exclude_background`.
- The country functions accept alpha-2 codes, alpha-3 codes and country names.

Counts:

- `SeqoutListCounts` accepts ArrayExpress (`E-MTAB-*`) and DDBJ GEA (`E-GEAD-*`) experiments.
- `pool_counts(accessions)` reads several studies into one AnnData on their shared features.
- `neighbor_agreement()` gives the share of neighbouring cells that have the same label, across batches.
- `counts.modalities()` reads a multimodal study into `{modality: AnnData}` on shared cells.
- `genes=` keeps only the named features. `gene_names=True` names the features by gene name. `sample="first"` reads the first preferred unit.
- The client reads `.loom`, `.h5mu`, NanoString `.RCC`, `.RData`, BD Rhapsody tables, featureCounts tables and cellranger-atac triplets. The `.rds` reader needs no R installation.
- The client reads a `.zip` of a matrix directory, alone or inside a `.tar` (GSE187438).
- A `.mtx` beside several cell-name and gene-name files takes the files that have its lengths. `_rownames` and `_colnames` tables are gene and cell names (GSE207192).
- Deposited per-cell annotation joins onto `obs` by cell barcode, across the usual barcode spellings.
- SpaceRanger coordinates, scale factors and the tissue image go into `obs`, `obsm["spatial"]` and `uns["spatial"]`.
- `counts.anndata(fragments=True)` downloads the ATAC fragments and their index.

Downloads:

- Downloads use `aria2c` or `axel` when one is on the `PATH`. `SEQOUT_DOWNLOADER` selects the tool.
- Downloads compare each file with the checksum that the archive publishes, and continue from the bytes of an earlier try.

### Fixed

- When the server answers a resume with 416 and no length, the client compares the size and fetches a short file again.
- `bind_counts()` and `anndata()` keep the feature columns when they bind two or more units.
- `sample_search(single_cell="flag")` operates without other filters.
- `microbes()` sends `exclude_background`. The server ignored `include_background`.
- `search()` uses `published_at` before `updated_at` for date filters and for `sortby="year"`.
- `SeqoutCounts` tries an `ftp://` URL again over `https://` when port 21 is blocked.
- A download that stops in the middle leaves no short file under the final name.
- An annotation table for a different library does not join through barcodes that agree by chance.

### Changed

- The `counts` extra needs anndata 0.13 or later.
- The raw matrix comes before a normalized copy, as in the R client.
- A study with no per-sample files has one preferred unit for each series-level file of the best rank (GSE234261). `matrices()` and `anndata()` read all of them.
- The client skips clonotype and `_tcr`/`_bcr` tables, DESeq2 results, `feature_reference` tables, `.maf` files and cellranger-dna `cnv_data.h5` files. A table with a name that ends in `metaData` is annotation.
- Downloads use a maximum of 8 parallel connections by default, and try FTP before HTTPS on `ftp.ncbi.nlm.nih.gov`.
- `longread_projects(is_single_cell=...)` replaces `single_cell=`.

### Removed

- `has_viral_reads` and `has_bacterial_reads`, as filters of `sample_search()` and as fields of `sample_search()` and `single_cell()`. Use the `microbe` filters.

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
