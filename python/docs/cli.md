---
description: "Reference for the seqout CLI commands: search, metadata, downloads, accession conversion, and Parquet."
---

# Command-Line Interface

The `seqout` command-line interface (CLI) searches the archives, shows metadata, downloads files, and runs SQL queries on Parquet files.

To see the options of a command or subcommand, add `--help`:

```bash
seqout --help
seqout search --help
```

## Search

To find studies across archives, run `search`. It uses the [seqout.org](https://seqout.org/) search engine; [How search works](https://seqout.org/howsearchworks) describes the query semantics.

```bash
seqout search "lung cancer single cell"
```

A search with metadata filters needs no query:

```bash
seqout search --organism "Homo sapiens" --db geo -d 2020:2023
```

Filters combine:

```bash
seqout search "liver" --assay ATAC-seq --sort citations --max 10
seqout search "liver" --country Japan --instrument "Illumina NovaSeq 6000"
```

### Search command options

| Option | Description |
| --- | --- |
| `--db` | Searches one source: `geo`, `sra`, `arrayexpress`, `ena`, `gsa`, `dra`, or `gea`. |
| `-O`, `--organism` | Filters by exact scientific name (e.g., `"Homo sapiens"`). |
| `-S`, `--strategy` | Filters by library strategy (e.g., `RNA-Seq`). |
| `-P`, `--platform` | Filters by sequencing platform (e.g., `ILLUMINA`). |
| `-C`, `--source` | Filters by library source (e.g., `TRANSCRIPTOMIC`). |
| `--country` | Filters by country of origin (e.g., `Japan`). |
| `--journal` | Filters by journal (e.g., `Nature`). |
| `--instrument` | Filters by instrument model (e.g., `"Illumina NovaSeq 6000"`). |
| `--assay` | Filters by assay (e.g., `RNA-seq`, `ATAC-seq`, `ChIP-seq`). |
| `--assay-class` | Filters by assay class (e.g., `Transcriptomic`). |
| `--multi-platform` | Keeps studies that used several platforms. |
| `--long-read` | Keeps studies with PacBio or Oxford Nanopore experiments. |
| `--single-cell` | Keeps studies that Seqout calls single-cell. |
| `--microbes` | Keeps screened studies with (`found`) or without (`none`) microbial detections. |
| `--nl` | Reads the query as an English sentence. |
| `--exact`, `--no-expand` | Reads the query as a boolean expression and matches the terms as typed, with no ontology synonyms. |
| `--exclude-ontology` | Leaves one ontology out of the synonym expansion. Repeatable. |
| `--case-sensitive` | Keeps studies whose title or summary has the query words in the same case. |
| `-d`, `--date` | Filters by release date (`published_at`): a year (`2020`), a date (`15-08-2020`), or a range (`2018:2022`). |
| `--sort` | Sorts by `citations`, `journal`, or `year`. |
| `-m`, `--max` | Sets the maximum number of results. |
| `-p`, `--page-size` | Sets the results shown on each screen page. |
| `-o`, `--saveto` | Writes the results to a file. The extension sets the format: `.csv`, `.tsv`, `.json`, `.xlsx`, `.parquet`, or `.rds`. |

### Boolean queries

To combine terms, write a boolean query. It takes parentheses `()`, quotes `""` for an exact phrase, a `*` wildcard at the end of a word, and the uppercase operators `AND`, `OR`, and `NOT`. Quote the whole query so the shell leaves the operators alone:

```bash
seqout search '("aging" OR "aged") (gut OR colon) immun*'
```

### Term expansion

Seqout expands a query with synonyms from eight ontologies: `MONDO`, `MeSH`, `HGNC`, `CHEBI`, `UBERON`, `CL`, `EFO`, and `CVCL`. A search for `masld` therefore also finds `nafld`.

To search the terms as typed, with no synonyms and no spelling correction, add `--exact`:

```bash
seqout search "spinal muscular atrophy" --exact
```

To drop the synonyms of one ontology and keep the rest, add `--exclude-ontology`:

```bash
seqout search "spinal muscular atrophy" --exclude-ontology MeSH --exclude-ontology CVCL
```

### Case-sensitive search

Search ignores case. To match the case of the query, add `--case-sensitive`:

```bash
seqout search LINE --case-sensitive
```

### Natural-language search

To search with an English sentence, add `--nl`:

```bash
seqout search "human PBMC 10x from 2023" --nl
```

`--nl` does not combine with `--single-cell` or `--microbes`.

### Filters from the reads

`--single-cell`, `--long-read`, and `--microbes` filter on what the screen of the raw reads found:

```bash
seqout search pbmc --single-cell               # studies that Seqout calls single-cell
seqout search pbmc --single-cell --long-read   # ... with a PacBio or Nanopore run
seqout search "HPV cervical" --microbes found  # screened, with a detection
seqout search "PBMC Rhapsody" --microbes none  # screened, with no detection
```

`--microbes` drops studies whose reads were not screened. It costs one lookup per result and stops after the first 200 results.

## Ontology

To see how a search expands a term, run `onto`:

```bash
seqout onto liver
```

```
                  liver: 3 synonym(s), 35 child(ren)
┏━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ relation ┃ term                       ┃ identifiers                  ┃
┡━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ term     │ liver                      │ UBERON:0002107, MeSH:D008099 │
│ synonym  │ iecur                      │ UBERON:0002107               │
│ synonym  │ livers                     │ MeSH:D008099                 │
│ child    │ bile ducts, intrahepatic ▸ │ MeSH:D001653                 │
│ child    │ biliary ductule            │ UBERON:0004058               │
└──────────┴────────────────────────────┴──────────────────────────────┘
▸ marks a term that expands further · identifiers are source CURIEs
```

The identifiers are CURIEs from the source ontologies, such as UBERON, MeSH, and HGNC.

To look up several terms, list them all:

```bash
seqout onto liver hpv16 "breast cancer"
```

### Ontology command options

| Option | Description |
| --- | --- |
| `--hops` | Sets how many synonym links to follow, 1 to 4 (default 2). |
| `--no-children` | Skips the child terms. Much faster. |
| `-m`, `--max` | Sets the synonyms and child terms listed for each term (default 25). |

## Collections

To list the studies of a seqout.org collection, run `collection` with its name: `single-cell`, `spatial`, `perturbation`, `longread`, `disease`, `tissue`, or `country`. `disease`, `tissue`, and `country` also take a disease term, tissue term, or country code:

```bash
seqout collection single-cell -f tissue=kidney -f has_matrix=true
seqout collection spatial -f platform=Xenium -n 0 -o xenium.csv
seqout collection country IN -f is_single_cell=true
seqout collection disease cancer
```

### Collection command options

| Option | Description |
| --- | --- |
| `-f`, `--filter NAME=VALUE` | Keeps studies where NAME is VALUE. Repeatable. |
| `--facets` | Lists the filter names, their values, and the study count of each value, then exits. |
| `-n`, `--limit N` | Sets the studies to return. `0` returns every match. Default: 100. |
| `-o`, `--saveto FILE` | Writes to FILE in the format its extension names: `.csv`, `.tsv`, `.json`, `.xlsx`, `.parquet`, or `.rds`. Without it, TSV goes to standard output. |

JSON and Parquet keep list values as lists. The other formats join them with `; `. `.rds` needs the `counts` extra, and `.xlsx` needs the `excel` extra.

## View dataset and sample metadata

To see the tables of a study or the attributes of a sample, run `show`. It detects the accession type and shows the matching view:

```bash
seqout show GSE12345
seqout show GSM5155196
seqout --enriched GSE168652   # harmonised sample labels
```

`show` prints a summary. To get every field of every sample, or to save the table, use [`seqout metadata`](#tables-of-one-study).

## Tables of one study

Four commands print one table of a study. `-o FILE` (or `--save-to FILE`) writes every row and column, in the format the extension names: `.csv`, `.tsv`, `.json`, and the others that `search -o` takes.

```bash
seqout metadata GSE153596                       # submitted sample metadata
seqout enrichment GSE153596 -o enriched.csv     # tissue, disease, cell type, ...
seqout pentimento GSE297547 -o calls.json       # read-derived calls for each sample
seqout metadata GSE297547 --enriched --pentimento -o samples.csv   # all three, joined on the sample
seqout fastqs GSE153596 --save-to fastqs.tsv    # one row per FASTQ file
seqout fastqs GSE153596 -o fastq/               # download the files
```

`--enriched` and `--pentimento` add columns to the submitted metadata. Each column name starts with its source: `submitted.`, `enriched.`, or `pentimento.`.

`fastqs` takes the flags of `bams`: `-o DIR` downloads the files, and `--save-to FILE` writes the list. Output to a pipe is TSV.

## Similar studies

To list the nearest studies in embedding space, run `similar`:

```bash
seqout similar GSE168652 -n 10
seqout similar GSE168652 -n 20 -o neighbors.tsv
```

## Counts as AnnData or Seurat

To read the counts files of a GEO, ArrayExpress, or GEA accession into one object, run `counts`. The object includes the sample metadata and the per-cell annotation.

```bash
seqout counts GSE297547                                  # list the units; no download
seqout counts GSE297547 -s GSM8994520 -o pbmc.h5ad       # AnnData
seqout counts GSM8994520 -o pbmc.rds                     # Seurat object
seqout counts SRP557129                                  # SRA study: reads its GEO series
seqout counts GSM8994520 --no-gene-names -o pbmc.h5ad    # raw feature identifiers
```

`.h5ad` needs the `counts` extra. `.rds` needs R with the `seqout` and `SeuratObject` packages, because the R package builds the object.

Features take their gene names from the deposited files, and the original identifier stays in the `gene_id` feature column. To keep the raw identifiers as feature names, pass `--no-gene-names`. For `.rds` output from files with no symbol column, the R package `genevintage` supplies the names when it is installed.

## BAM files

To list the alignment files the authors submitted, run `bams`. These BAM files keep the barcode tags, methylation marks, and structural annotations of the original submission.

```bash
seqout bams ERP117016
```

The `readable` column shows the access each file needs:

```
                        ERP117016 (1.6 GB): page 1/103 · 412 files
┏━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━┳━━━━━━━━━┳━━━━━━━━━━┓
┃ run        ┃ experiment ┃ title                  ┃ file                  ┃ type ┃    size ┃ readable ┃
┡━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━╇━━━━━━━━━╇━━━━━━━━━━┩
│ ERR3507860 │ ERX3529074 │ NextSeq 500 sequencing │ S6113.E3.L2.1240k.bam │ bam  │ 27.0 MB │ yes      │
│ ERR3507863 │ ERX3529077 │ NextSeq 500 sequencing │ S6113.E3.L5.1240k.bam │ bam  │ 26.2 MB │ yes      │
└────────────┴────────────┴────────────────────────┴───────────────────────┴──────┴─────────┴──────────┘
← prev · → next · q quit: -o DIR to download
```

`bams` accepts a study, experiment, or run accession:

```bash
seqout bams ERP117016    # study
seqout bams ERX3529074   # experiment
seqout bams ERR3507860   # run
```

### BAM command options

| Option | Description |
| --- | --- |
| `-o`, `--out` | Downloads the openly readable BAM files into the given directory. |
| `--save-to` | Writes the full manifest, with URLs and checksums, to a file. The extension sets the format: `.csv`, `.tsv`, `.json`, `.xlsx`, `.parquet`, or `.rds`. |
| `-m`, `--max` | Sets the rows on each screen page (default 20). |

To feed your own download script, write the manifest with `--save-to`. It includes the links to requester-pays files:

```bash
seqout bams SRP071083 --save-to bams.csv
# Wrote 276 row(s) to bams.csv (276 requester-pays)
```

For files in requester-pays buckets, `bams` prints the AWS CLI commands that download them on your account:

```bash
seqout bams SRP071083
# 276 of 276 file(s) are in requester-pays storage.
# Downloading them bills your own account:
#   aws s3 cp --request-payer requester s3://sra-pub-src-5/SRR3202509/PG29.bam .
```

When the archive publishes an MD5 checksum, the CLI checks each downloaded file against it and deletes a file that does not match.

## Download metadata or data files

To save the metadata or data files of an accession, run `download`. Without options, it writes the study metadata as a JSON file and a CSV file with one row per sample:

```bash
seqout download GSE12345
```

Given a run accession such as `SRR13711483`, `download` finds its study and downloads that run only.

In a terminal, `download` without options opens a menu of the files available for the accession, to pick the ones to download.

### Download options

| Option | Description |
| --- | --- |
| `--fastq` | Downloads raw reads as FASTQ. |
| `--sra` | Downloads NCBI's full-quality SRA copy, from the anonymous AWS mirror when one exists. |
| `--sra-lite` | Downloads raw reads as SRA Lite (binned quality scores). |
| `--supplementary` | Downloads the study's processed supplementary files. |
| `--sample-supplementary` | Downloads each sample's processed supplementary files. |
| `-o`, `--out` | Sets the output directory or file path. |

## Accession format conversions

To find related accessions of another type, run `convert` with one or more accessions and the target type in `--to`:

```bash
seqout convert GSE12345 --to srp
seqout convert SRP123456 SRP123457 --to gsm
```

The target types are `study`, `experiment`, `sample`, `run`, and the aliases `srp`, `srx`, `srs`, `srr`, `gsm`, `gse`, `pmid`, and `doi`.

The most common conversions have their own commands:

```bash
seqout gse-to-srp GSE12345
seqout srr-to-srp SRR13711483
seqout srp-to-gse SRP123456
```

To save the result, add `-o` or `--saveto`.

## Search datasets by publication

To list the datasets linked to a publication, run `pmid` with a PubMed ID or a DOI:

```bash
seqout pmid 34764296
seqout pmid 10.1038/ng.2214
```

## Search datasets by author

To list the datasets linked to an author, run `author`. The table also lists the author's institutions.

```bash
seqout author "Aviv Regev"
```

## Enable Parquet mode in standard commands

To read a Parquet source instead of the REST API, add `--parquet` to `show`, `download`, `pmid`, `author`, or `convert`:

```bash
# The configured Parquet source
seqout gse-to-srp GSE12345 --parquet

# A local Parquet directory
seqout show SRP123456 --parquet /data/seqout

# A remote Parquet URL
seqout pmid 34764296 --parquet https://seqout.org/data
```

To set a Parquet source, see [Parquet Backend](parquet.md).

## Parquet backend

To manage local Parquet files and run SQL queries offline, run `parquet` with one of four subcommands:

-   `download`: downloads the published Parquet files.
-   `query`: runs SQL queries with DuckDB.
-   `show`: shows study records offline.
-   `set-source`: saves a default Parquet source.
