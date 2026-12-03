---
description: "Reference for the seqout CLI commands: search, metadata, downloads, accession conversion, and Parquet."
---

# Command-Line Interface

The `seqout` command-line interface (CLI) searches the archives, shows metadata, downloads files, and runs SQL queries on the Parquet dump.

For the options of a command or subcommand, add `--help`:

```bash
seqout --help
seqout search --help
```


## search

`search` finds studies across archives with the [seqout.org](https://seqout.org/) search engine. See [How search works](https://seqout.org/howsearchworks) for query semantics.

```bash
seqout search "lung cancer single cell"
```

A search with metadata filters needs no query string:

```bash
seqout search --organism "Homo sapiens" --db geo -d 2020:2023
```

### Search command options

| Option | Description |
| --- | --- |
| `--db` | Limits search to one source: `geo`, `sra`, `arrayexpress`, `ena`, `gsa`, `dra`, or `gea`. |
| `-O`, `--organism` | Filters by exact scientific name (e.g., `"Homo sapiens"`). |
| `-S`, `--strategy` | Filters by library strategy (e.g., `RNA-Seq`). |
| `-P`, `--platform` | Filters by sequencing platform (e.g., `ILLUMINA`). |
| `-C`, `--source` | Filters by library source (e.g., `TRANSCRIPTOMIC`). |
| `--country` | Filters by geographic origin country (e.g., `Japan`). |
| `--journal` | Filters by publishing journal (e.g., `Nature`). |
| `--instrument` | Filters by sequencer instrument model (e.g., `"Illumina NovaSeq 6000"`). |
| `--assay` | Filters by assay method (e.g., `RNA-seq`, `ATAC-seq`, `ChIP-seq`). |
| `--assay-class` | Filters by high-level assay class (e.g., `Transcriptomic`). |
| `--multi-platform` | Filters for studies that used multiple platforms. |
| `--long-read` | Restricts to studies with PacBio or Oxford Nanopore experiments. |
| `--single-cell` | Keeps studies that seqout calls single-cell. |
| `--microbes` | Keeps screened studies with (`found`) or without (`none`) microbial detections (reads the first 200 results). |
| `--nl` | Parses the query as a natural-language sentence on the server. |
| `--exact` | Reads the query as a boolean expression. |
| `--no-expand` | Searches the words as typed, with no ontology synonyms. Same flag as `--exact`. |
| `--exclude-ontology` | Keeps one ontology out of the expansion. Repeatable. |
| `--case-sensitive` | Keeps only studies whose title or summary has the query words in the exact case. |
| `-d`, `--date` | Filters by update date. Accepts year (`2020`), exact date (`15-08-2020`), or range (`2018:2022`). |
| `--sort` | Sorts search results by `citations`, `journal`, or `year`. |
| `-m`, `--max` | Sets the maximum number of results. |
| `-p`, `--page-size` | Sets the number of results on each page of the screen. |
| `-o`, `--saveto` | Writes search results to a file. The extension selects the format: `.csv`, `.tsv`, `.json`, `.xlsx`, `.parquet` or `.rds`. |

You can combine filters in one search:

```bash
seqout search "liver" --assay ATAC-seq --sort citations --max 10
seqout search "liver" --country Japan --instrument "Illumina NovaSeq 6000"
```

### Structured search queries

A structured search is a boolean query. It uses parentheses `()`, quotes `""` for an exact phrase, and a `*` wildcard at the end of a word. The operators `AND`, `OR`, and `NOT` are uppercase. Put the full query in quotes so that your shell does not read the operators:

```bash
seqout search '("aging" OR "aged") (gut OR colon) immun*'
```

A structured search matches the terms as typed. It adds no synonyms and corrects no spelling.

### Term expansion

By default the server expands a search query with synonyms from eight ontologies (`MONDO`, `MeSH`, `HGNC`, `CHEBI`, `UBERON`, `CL`, `EFO`, `CVCL`). Thus a search for `masld` also finds `nafld`.

Use the `--exact` option to search for the query terms only, without synonyms.

```bash
seqout search "spinal muscular atrophy" --exact
```

To remove the synonyms of one ontology and keep the others, use the `--exclude-ontology` option.

```bash
seqout search "spinal muscular atrophy" --exclude-ontology MeSH --exclude-ontology CVCL
```

### Case-sensitive search

By default search ignores case. The `--case-sensitive` option matches the case of your query.

```bash
seqout search LINE --case-sensitive
```

## Ontology

Use the `onto` command to look up terms in the ontology graph. A search matches concepts, not words: `"masld"` finds studies that contain `"nonalcoholic fatty liver disease"` because the two labels map to the same concept node. The `onto` command shows these links and the source identifiers.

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

Identifiers are CURIEs from source ontologies (such as UBERON, MeSH, and HGNC). A `▸` marks a child node that has children of its own.

You can look up several terms in one call. The command reports the terms that are not in the ontology graph as missing:

```bash
seqout onto liver hpv16 "breast cancer"
```

### Ontology command options

| Option | Description |
| --- | --- |
| `--hops` | Maximum search depth for synonym links (values 1 to 4, default is 2). |
| `--no-children` | Skips the child node queries when the lookup is by identifier. |
| `-m`, `--max` | Sets the maximum number of synonyms and children for each term (default is 25). |


## Collections

The `collection` command lists the studies of a collection page on seqout.org:
`single-cell`, `spatial`, `perturbation`, `longread`, `disease`, `tissue` or
`country`. The last three take the collection, the tissue term or the country
code as a second argument.

```bash
seqout collection single-cell -f tissue=kidney -f has_matrix=true
seqout collection spatial -f platform=Xenium -n 0 -o xenium.csv
seqout collection country IN -f is_single_cell=true
```

`--facets` prints every filter of a view with its values and study counts:

```bash
seqout collection spatial --facets
```

### Collection command options

| Option | Description |
| --- | --- |
| `-f`, `--filter NAME=VALUE` | Keep studies where NAME is VALUE. Repeatable. The names are the keyword arguments of the `fetch_*_projects` method of the view. |
| `--facets` | Print the filters and their values, then exit. |
| `-n`, `--limit N` | Studies to return. `0` returns every match. Default: 100. |
| `-o`, `--saveto FILE` | Write to FILE in the format its extension names: `.csv`, `.tsv`, `.json`, `.xlsx`, `.parquet` or `.rds`. Without it, TSV goes to standard output. |

JSON and Parquet keep list values as lists. The other formats join them with `; `. `.rds` needs the `counts` extra and `.xlsx` needs the `excel` extra (`pip install "seqout[excel]"`).

## BAM files

The `bams` command lists the alignments that the authors submitted, against the reference genome that they chose. A BAM file keeps the barcode tags, methylation marks, and structural annotations of the deposit.

```bash
seqout bams ERP117016
```

The command lists alignment files and their access requirements before the download:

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

### BAM command options

| Option | Description |
| --- | --- |
| `-o`, `--out` | Downloads the BAM files that are open to all into the given directory. |
| `--save-to` | Writes the full file manifest, with URLs and checksums, to a file. The extension selects the format: `.csv`, `.tsv`, `.json`, `.xlsx`, `.parquet` or `.rds`. |
| `-m`, `--max` | Sets the number of rows on each page of the screen (default is 20). |

To use the manifest in your own download script, write it with `--save-to`. It also has the links to requester-pays files:

```bash
seqout bams SRP071083 --save-to bams.csv
# Wrote 276 row(s) to bams.csv (276 requester-pays)
```

For files in requester-pays cloud buckets, the command shows the filenames and the AWS CLI commands that download them with your credentials:

```bash
seqout bams SRP071083
# 276 of 276 file(s) are in requester-pays storage.
# Downloading them bills your own account:
#   aws s3 cp --request-payer requester s3://sra-pub-src-5/SRR3202509/PG29.bam .
```

The CLI compares each downloaded file with its MD5 checksum when the archive publishes one. It deletes a file that does not match.

The command accepts any accession type:
```bash
# Query study alignments
seqout bams ERP117016

# Query single experiment alignments
seqout bams ERX3529074

# Query single run alignments
seqout bams ERR3507860
```


## View dataset and sample metadata

Use the `show` command to see the tables of a study or the attributes of a sample. The command finds the accession type and shows the view for that type.

```bash
seqout show GSE12345
seqout show GSM5155196
seqout --enriched GSE168652   # harmonised sample labels
```

`show` gives a summary. To get every field of every sample, or to save the table, use [`seqout metadata`](#tables-of-one-study).

## Similar studies

Use `similar` to list precomputed nearest-neighbor studies in embedding space:

```bash
seqout similar GSE168652 -n 10
seqout similar GSE168652 -n 20 -o neighbors.tsv
```


## Download metadata or data files

Use the `download` command to save metadata or data files. Without options, the command writes the metadata of a study as a JSON file and a CSV file. The CSV file has one row for each sample:

```bash
seqout download GSE12345
```

### Download options

| Option | Description |
| --- | --- |
| `--fastq` | Downloads raw sequencing reads in FASTQ format. |
| `--sra` | Downloads NCBI's full-quality SRA copy, from the anonymous AWS mirror when there is one. |
| `--sra-lite` | Downloads raw sequencing reads in SRA Lite format (binned quality scores). |
| `--supplementary` | Downloads study-level processed supplementary files. |
| `--sample-supplementary` | Downloads per-sample processed supplementary files. |
| `-o`, `--out` | Sets the output directory or file path. |

If you pass a run accession (e.g., `SRR13711483`), the command finds its study and downloads that run only.

When you run `download` in a terminal without options, the CLI shows a menu. The menu lists the files available for the accession, and you select the files to download.


## Accession format conversions

Use the `convert` command to convert accessions to related accessions of a different type.

### Generic conversion

Give one or more accessions and set the target type with `--to`:

```bash
seqout convert GSE12345 --to srp
seqout convert SRP123456 SRP123457 --to gsm
```

The target types are `study`, `experiment`, `sample`, `run`, and the aliases `srp`, `srx`, `srs`, `srr`, `gsm`, `gse`, `pmid`, and `doi`.

### Shorthand conversion commands

The most common conversions have short commands:

```bash
seqout gse-to-srp GSE12345
seqout srr-to-srp SRR13711483
seqout srp-to-gse SRP123456
```

To save the result to a file, use the `-o` or `--saveto` option.


## Search datasets via publication

Use the `pmid` command to list the datasets linked to a publication. It accepts a PubMed ID or a DOI:

```bash
seqout pmid 34764296
seqout pmid 10.1038/ng.2214
```


## Search datasets via authors

Use the `author` command to list the datasets linked to an author:

```bash
seqout author "Aviv Regev"
```

The table also lists the institutions of the author.


## Enable Parquet mode in standard commands

The `show`, `download`, `pmid`, `author`, and `convert` commands accept the `--parquet` flag. With the flag, the command reads your Parquet source and sends no request to the REST API:

```bash
# Query the configured Parquet source
seqout gse-to-srp GSE12345 --parquet

# Query using a specific local Parquet directory
seqout show SRP123456 --parquet /data/seqout

# Query using a specific remote Parquet URL
seqout pmid 34764296 --parquet https://seqout.org/data
```

To set a Parquet source, see [Parquet Backend](parquet.md).


## Parquet backend

Use the `parquet` command to manage local Parquet files and run SQL queries offline. It has four subcommands:

-   `download`: Downloads the published Parquet files.
-   `query`: Runs SQL queries with DuckDB.
-   `show`: Shows study records offline.
-   `set-source`: Saves a default Parquet source.

See [Parquet Backend](parquet.md).

## Tables of one study

Four commands print one table of a study. `--save-to FILE` writes every row and
column; the extension gives the format (`.csv`, `.tsv`, `.json`, and the others
that `search -o` takes).

```bash
seqout metadata GSE153596                       # the submitted sample metadata
seqout enrichment GSE153596 -o enriched.csv     # tissue, disease, cell type, ...
seqout pentimento GSE297547 -o calls.json       # read-derived calls for each sample
seqout metadata GSE297547 --enriched --pentimento -o samples.csv   # the three tables, joined on the sample
seqout fastqs GSE153596 --save-to fastqs.tsv    # one row for each FASTQ file
seqout fastqs GSE153596 -o fastq/               # download the files
```

`--enriched` and `--pentimento` add columns to the submitted metadata. A column
name starts with `submitted.`, `enriched.` or
`pentimento.`, which names its source.

`fastqs` takes the flags of `bams`: `-o DIR` downloads and `--save-to FILE`
writes the list. Output to a pipe is TSV. An `.xlsx` file needs the `excel`
extra: `pip install "seqout[excel]"`.

## Counts as AnnData or Seurat

`seqout counts` reads the counts files of a GEO, ArrayExpress or GEA accession
into one object. The sample metadata and the per-cell annotation are joined in.

```bash
seqout counts GSE297547                                  # list the units; no download
seqout counts GSE297547 -s GSM8994520 -o pbmc.h5ad       # AnnData (features named by gene name)
seqout counts GSM8994520 -o pbmc.rds                     # Seurat object
seqout counts SRP557129                                  # an SRA study: its GEO series is used
seqout counts GSM8994520 --no-gene-names -o pbmc.h5ad    # keep raw feature identifiers
```

`.h5ad` needs the `counts` extra. `.rds` needs R with the `seqout` and
`SeuratObject` packages, because the R package builds the object.

Features are named by gene name by default (`--gene-names`), keeping the original
identifier as a feature column (`gene_id`). Pass `--no-gene-names` to keep the raw
identifiers. The names come from the deposited files; for `.rds` output, if the
files give no symbol column, the R package `genevintage` is used when installed.

## Search filters from the reads

```bash
seqout search pbmc --single-cell               # studies that seqout calls single-cell
seqout search pbmc --single-cell --long-read   # ... with a PacBio or Nanopore run
seqout search "HPV cervical" --microbes found  # screened, with a detection
seqout search "PBMC Rhapsody" --microbes none  # screened, with no detection
```

`--microbes` drops a study whose reads were not screened. It makes one lookup
for each result and stops after the first 200 results.

