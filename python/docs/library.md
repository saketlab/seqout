---
description: "The seqout Python library: metadata, search with filters, counts matrices, and file downloads."
---

# Python Library

## Connect to a backend

`connect()` opens a client. The `backend` argument selects the backend:

```python
from seqout import connect

# Connect to the REST API backend (default)
sq = connect()

# Connect to the Parquet backend using DuckDB
pq = connect(backend="parquet")
```

The client is a context manager. A `with` block closes it at the end of the block:

```python
from seqout import connect

with connect() as sq:
    results = sq.search("lung cancer", db="geo")
```

## Retrieve study datasets

To load study metadata, call `get()` with an accession from any archive: a study, an experiment, a sample, a run, or a BioSample.

The client finds the related records in the other archives and returns a `Dataset`:

```python
with connect() as sq:
    dataset = sq.get("GSE168652")

    dataset.meta          # Study-level metadata
    dataset.samples       # Per-sample metadata records
    dataset.experiments   # Library preparation metadata
    dataset.runs          # Sequencing run details and URLs
    dataset.pubs          # Associated publication records
    dataset.links         # Resolved accession mappings in other archives
    dataset.enriched      # Harmonized cell-level and sample-level metadata
    dataset.similar       # Nearest-neighbor studies in embedding space
    dataset.single_cell   # Per-sample Pentimento metrics and microbial flags
    dataset.fastqs        # One row for each FASTQ file, with its URL, size and checksum
    dataset.sample_table  # samples, enriched and single_cell joined on the sample
```

The columns of `sample_table` start with `submitted.`, `enriched.` or `pentimento.`, which names their source.

`Dataset` fields load on first access and cache their results.

The `Dataset` gives the parent accessions and the archive types:

```python
dataset.kind      # Accession classification (e.g., series, study, sample, run)
dataset.project   # Mapped study or series accession
dataset.sra       # Parent SRA study accession
dataset.geo       # Parent GEO series accession
```

For a run, a sample, or an experiment accession, the `detail` field has the attributes of that record:

```python
# Query detailed run metadata
run_detail = sq.get("SRR13927092").detail

# Query detailed sample metadata
sample_detail = sq.get("GSM5155196").detail
```

### Accession prefixes

The library accepts accessions from GEO, SRA, ENA, DDBJ, ArrayExpress, GEA, and GSA:

| Query Accession | Accession Type | Resolved Study Accession |
|---|---|---|
| `GSE168652`, `GSM5155196` | GEO Series, GEO Sample | Mapped GEO Series |
| `SRP310139`, `SRX10306523`, `SRS8447424`, `SRR13927092` | SRA Study, Experiment, Sample, Run | Mapped SRA Study |
| `PRJNA1458007`, `SAMEA7015536` | ENA Study, BioSample | Mapped ENA Study |
| `DRP016022`, `DRX817961`, `DRR839815` | DDBJ Study, Experiment, Run | Mapped DDBJ Study |
| `CRA002740`, `CRX117570`, `CRR143507`, `HRA000925` | GSA Study, Experiment, Run, GSA-Human Study | Mapped GSA Study |
| `E-MTAB-16863`, `E-GEAD-657` | ArrayExpress/GEA Series | The Series itself |

A microarray dataset has no sequencing runs, so its `runs` field is an empty container.

### Unmapped accessions

If an accession has no parent record in the index, the `project` property raises a `SeqoutError`:

```python
sq.get("SAMD01591578").project
# SeqoutError: could not find the study that SAMD01591578 (a biosample) belongs to.
```

If the accession format is not valid, `get()` raises an error and sends no API request.

## Search for studies

To search for studies, call `search()` with a text query, metadata filters, or both:

```python
with connect() as sq:
    results = sq.search("lung cancer", db="geo", organism="Homo sapiens")
    for r in results:
        print(r.accession, r.title, r.citation_count)
```

You can also pass a `SearchParams` object:

```python
from seqout import SearchParams

params = SearchParams(q="lung cancer", db="geo", organism="Homo sapiens")
results = sq.search(params)
```

`search()` reads all the pages and returns all the matches. To get fewer records, set `limit`:

```python
# Retrieve all matches
results_all = sq.search("lung cancer", db="geo")

# Retrieve a maximum of 25 matches
results_limited = sq.search("lung cancer", db="geo", limit=25)
```

### Search filters

You can combine these keyword arguments:

*   `db` or `source`: Limits the search to one archive (e.g., `geo`, `sra`).
*   `organism`: Filters by scientific name (e.g., `Homo sapiens`).
*   `library_strategy`, `library_source`, `platform`, `instrument_model`: Filters by library and sequencer.
*   `assay_l1`, `assay_l2`: Filters by assay class and by assay.
*   `country`, `geo_country`, `geo_city`, `geo_state`, `geo_lat`, `geo_lng`, `geo_radius_km`: Filters by location.
*   `journal`: Filters by journal.
*   `multi_platform`: If `True`, returns studies that used more than one platform.
*   `date_from`, `date_to`: Filters by the update date in the archive.
*   `published_after`, `published_before`: Filters by the release date of the study.
*   `pub_date_after`, `pub_date_before`: Filters by the publication date of the paper.
*   `sample_tissue`, `sample_disease`, `sample_cell_type`: Keeps studies that have a sample with that value.
*   `single_cell`: If `True`, keeps the studies that seqout calls single-cell.
*   `microbes`: `"found"` keeps the screened studies with a detection. `"none"` keeps the screened studies with no detection.

The `microbes` filter makes one lookup for each result. It reads the first 200 results and gives a warning when there are more.

> [!WARNING]
> You cannot combine the `library_source` filter with `assay_l1`, `assay_l2`, or a `geo_*` filter. They use different indexes.

### Structured searches

A query with uppercase operators (`AND`, `OR`, `NOT`), parentheses `()`, or a `*` wildcard at the end of a word is a structured search:

```python
results = sq.search('("aging" OR "aged") (gut OR colon) immun*')
```

A structured search matches the terms as typed. It adds no synonyms and corrects no spelling.

For the same match on a query without operators, set `structured=True`:

```python
# Standard search with synonym expansion
sq.search("liver cancer")

# Exact term search
sq.search("liver cancer", structured=True)
```

### Term expansion

The server expands a query before it runs. It adds the synonyms of each term from eight ontologies (`MONDO`, `MeSH`, `HGNC`, `CHEBI`, `UBERON`, `CL`, `EFO`, `CVCL`), so a search for `masld` also finds `nafld`.

```python
# The words as typed; same request as structured=True
sq.search("spinal muscular atrophy", expand=False)

# Expansion on, but without these two sources
sq.search("spinal muscular atrophy", exclude_ontology=["MeSH", "CVCL"])
```

A term that is in two ontologies stays in the expansion while one of them is enabled. The client refuses an unknown ontology name before the request. `search/structured` filters (`assay_l1`, `geo_*`, ...) do not expand, and an ontology name with them is an error.

### Case-sensitive search

Search ignores case, so `"LINE"` also finds every "cell line". Set `case_sensitive=True` to keep only the studies whose title or summary has each query word as a whole word, in the case you typed:

```python
sq.search("LINE", case_sensitive=True)
```

The words still follow the `OR`, `AND` and `NOT` of the query, and a `*` at the end of a word still matches a prefix. Spelling correction is off. `search/structured` filters (`assay_l1`, `geo_*`, ...) have no case-sensitive match, and a combination of them with `case_sensitive` is an error.

### Search with a sentence

`search_nl()` takes one English sentence. The server turns it into a query and filters, then searches. `.parsed` on the result shows how the server read the sentence:

```python
with connect() as sq:
    hits = sq.search_nl("human PBMC 10x from 2023", limit=5)
    hits.parsed["filters"]  # {'organism': ['Homo sapiens'], 'year_from': 2023}
    hits.parsed["q"]        # 'pbmc 10x'

    # parse only, no search
    sq.search_nl("mouse liver ATAC after 2022", dry_run=True).parsed
```

Words that match no filter stay in the query text `q`. The client gives each server warning as a Python warning. The server does not apply a negation such as "excluding mouse", so the client warns and you filter the rows yourself. `search_nl()` returns one page of at most 200 rows; to read more, give the parsed filters to `search()`.

### Sort search results

To sort the results, set `sortby` (`"citations"`, `"journal"`, or `"year"`) and `order` (`"desc"` or `"asc"`):

```python
results = sq.search("hepatocellular carcinoma", sortby="citations", order="desc")
```

### Count, correct and discover

`search_facets()` counts a query's whole match set per organism, country,
library strategy and source, instrument, platform and journal, without paging
through it. Rows are `facet`, `value`, `count` and `score` (the summed match
rank). `total` and `max_rank` ride on the result. Filters narrow the set
counted: `db`, `organism`, `country`, `library_strategy`, `library_source`,
`instrument_model`, `platform`, `journal`, `multi_platform`, `year_from` and
`year_to`. `search_suggest()` corrects a query that returned nothing.

```python
with connect() as sq:
    f = sq.search_facets("liver cancer", organism="Homo sapiens")
    f.total
    f.to_df().query("facet == 'library_strategy'")

    sq.search_suggest("livre cancr")[0].corrected_query  # "liver cancer"
```

The discovery lists enumerate the values a filter will match, each with a
count: `list_organisms(common_names=False)`, `list_assays(country=None)` (both
assay levels, in a `level` column), `list_platforms()` (per-archive counts),
`list_library_strategies()`, `list_instrument_models()`, `list_journals(limit=500)`,
`list_centers(limit=500)` (`limit` runs 1 to 5000), and
`list_sample_values(column=None, limit=50)` (the 17 harmonised sample columns
for `sample_search()` and their top values). `search_investigators()` ranks
senior (or all) authors behind a search query, and `similar()` finds nearest
neighbors in embedding space. `convert()` batch-resolves accessions across
archives, `tissue_microbes()` returns corpus-wide microbial detection rates by
tissue, and `last_updated()` reports archive freshness timestamps. Each returns
a container with `to_df()`. Like the search itself, these read the REST API only.

## Explore ontology mappings

The search engine finds synonyms in an ontology graph: `"masld"` and `"nonalcoholic fatty liver disease"` are one concept. To see the synonyms and identifiers of a term, call `ontology()`:

```python
with connect() as sq:
    term = sq.ontology("liver")

    print(term.xrefs)          # Mapped ontology CURIEs (e.g., UBERON:0002107)
    print(term.sources)        # Source ontologies (e.g., UBERON, MeSH)
    print(term.synonyms)       # Synonym terms matched by the search
    print(term.children)       # Child terms in the ontology hierarchy

    # The identifiers of a term and of the terms below it
    sq.ontology_descendants("plasma cell", depth=1, ontology="CL")
```

If a term is not in the ontology graph, the function returns `None`.

The `max_hops` argument (1 to 4, default 2) sets how far the synonym search goes. `children=False` skips the child node lookups, which is faster:

```python
sq.ontology("breast cancer", children=False)
```

### Map a metadata column to ontology identifiers

Metadata tables hold free text: `"T cell"`, `"hepatocyte"`, `"HeLa"`. `map_to_ontology()` looks each label up in that same graph and puts the CURIEs beside it, as `<column>_ontology_id`:

```python
meta = pd.DataFrame({"celltype": ["T cell", "hepatocyte", "HeLa"]})

sq.map_to_ontology(meta, "celltype")
#      celltype         celltype_ontology_id
# 0      T cell      CL:0000084,MeSH:D013601
# 1  hepatocyte      CL:0000182,MeSH:D022781
# 2        HeLa        CVCL_0030,EFO:0001185

# Cell Ontology identifiers alone, and several columns at once
sq.map_to_ontology(meta, ["celltype", "tissue"], ontology="CL")

# Let a label with no identifier of its own borrow from a synonym
sq.map_to_ontology(meta, "celltype", use_synonyms=True)
```

Unknown labels and empty cells become NA. Labels use their own identifiers by default. `use_synonyms=True` fills missing identifiers from synonyms within `max_hops` (default 1). Synonym links can join narrower concepts, such as `"t cell"` and `"immature t cell"`. Each distinct label requires one request.

### Match deposited labels to an ontology

`map_to_ontology()` needs a label the graph already knows. Deposited cell-type labels rarely are: `"CD14 Mono"`, `"CD4 TCM"`, `"12_B cells"`. `match_ontology()` tries each label as typed, then rewritten towards the ontology's wording, then searched for by name, and reports which step found it:

```python
sq.match_ontology(
    ["CD14 Mono", "CD4 TCM", "B cells", "Memory CD8 T GZMB+", "Doublet"], ontology="CL"
)
#                 label                      query          id                                            name       match  score
# 0           CD14 Mono              cd14 monocyte  CL:0001054                          cd14 positive monocyte       fuzzy    1.0
# 1             CD4 TCM  cd4 central memory t cell  CL:0000904  central cd4 positive, alpha beta memory t cell       fuzzy    1.0
# 2             B cells                     b cell  CL:0000236                                          b cell  normalised    1.0
# 3  Memory CD8 T GZMB+     memory cd8 t gzmb cell  CL:0000909          cd8 positive, alpha beta memory t cell     partial    0.8
# 4             Doublet               doublet cell         NaN                                             NaN         NaN    NaN
```

`match` says how the term was found. `"exact"` and `"normalised"` are names the graph holds, and `"fuzzy"` is the closest name the search returned. `"partial"` is a term found after words the ontology has no term for (`GZMB` above) were set aside. `score` is the share of words the label and the term have in common. A closest name is not always the right cell, so read the `"fuzzy"` and `"partial"` rows before you use them.

Name the `ontology`: without it a gene symbol can claim a label (`"HSPC"` is a heat shock protein to HGNC). The API allows 100 requests a minute and a label costs three or more, so a few hundred labels take some minutes. `search_ontology("plasmacytoid dendritc", ontology="CL")` is the name search on its own.

## Find publications and authors

These methods look up publications, authors, and metadata classes:

```python
with connect() as sq:
    # Resolve datasets linked to a PMID
    pub_datasets = sq.paper(pmid="34764296")

    # Resolve datasets linked to an author
    author_datasets = sq.author("Aviv Regev")

    # Check accession classification
    classification = sq.classify("GSE168652")

    # Retrieve short summaries for multiple projects
    summaries = sq.summaries(["GSE168652", "GSE100379"])

    # Export BibTeX citations ("original" or "all" including reanalyses)
    bibtex = sq.citations("GSE151530", type="original")
```

## Corpus-wide collections

Each collection exposes `*_summary` (corpus totals), `*_facets` (filter
values), and `*_projects` (the studies, `limit=None` walks every page):

```python
with connect() as sq:
    # Single-cell studies with genetic or chemical perturbation evidence
    sq.perturbation_summary()
    sq.perturbation_projects(min_confidence="medium", data_availability="both")

    # Spatial transcriptomics studies, by named platform
    sq.spatial_projects(platform="Xenium", organism="Homo sapiens")

    # Single-cell corpus, any archive
    sq.singlecell_projects(chemistry="10x 3' v3", organism="Homo sapiens")

    # PacBio / Oxford Nanopore studies
    sq.longread_projects(technology="Oxford Nanopore")

    # Studies submitted from one country (alpha-2, alpha-3, or country name)
    sq.country_projects("IN", organism="Homo sapiens")
    sq.country_projects("India", organism="Homo sapiens")

    # Free-text UBERON tissue or MONDO disease terms
    sq.tissue_projects("liver")
    sq.disease_projects("rare", organism="Homo sapiens")  # or a MONDO term
```

## Construct sample cohorts

To collect samples from all studies into a cohort, use `sample_search()`. It needs one filter or more.

```python
with connect() as sq:
    cohort = sq.sample_search(
        organism="Homo sapiens", sex="female", tissue="liver", age_min_years=50
    )
    print(f"Matches found: {cohort.total}")
```

A filter accepts a CURIE for an ontology term. The search also returns the samples of the descendant terms unless you set `include_descendants=False`:

```python
sq.sample_search(disease_ontology_id="MONDO:0005061", include_descendants=False)
```

The `microbe` argument keeps the samples whose reads contain that microbe:

```python
# Find liver samples containing hepatitis B virus sequences
hbv_samples = sq.sample_search(tissue="liver", microbe="HBV")
```

`microbe_detections()` gives one row for each sample, organism and run.
`validated_only=True` keeps detections that pass the viral gate:

```python
from seqout import microbe_detections

microbe_detections(hbv_samples, validated_only=True)
```

`microbe_tier` (`"any"`, `"low_breadth"` or `"high_breadth"`) and `microbe_exclude_background=True` narrow which detections count.

`single_cell` chooses how a sample counts as single-cell. `"flag"` reads `assay_is_single_cell`, which is missing for most samples. `"assay"` reads the assay text. `"either"` accepts both:

```python
sq.sample_search(tissue="lung", single_cell="either", limit=100)
```

### A worked cohort: CAR-T in acute lymphoblastic leukemia

Submitters write the therapy as "CAR T" or "CAR-T". `treatment` matches a
substring. Each spelling finds a different set of samples:

```python
from collections import Counter

spellings = ["CAR T", "CAR-T"]

with connect() as sq:
    {s: sq.sample_search(treatment=s, limit=1).total for s in spellings}

    # each spelling, then each sample once
    cohort = {}
    for s in spellings:
        for row in sq.sample_search(treatment=s, disease_ontology_id="MONDO:0004967"):
            cohort.setdefault(row.sample, row)
```

`MONDO:0004967` is acute lymphoblastic leukemia. The search includes its subtypes.
`sample_type` separates cell lines from patient samples:

```python
Counter(r.sample_type for r in cohort.values()).most_common()
patients = [r for r in cohort.values() if r.sample_type != "Cell Line"]
```

Some submitters give the CAR antigen in the free text of `treatment`:

```python
def target(text):
    text = (text or "").lower()
    return "CD19" if "cd19" in text else "CD22" if "cd22" in text else "not stated"

Counter(target(r.treatment) for r in patients).most_common()
```

`single_cell_only` keeps samples that the read screen calls single-cell. Most
of these samples record no disease. Remove the disease filter:

```python
with connect() as sq:
    sc = {}
    for s in spellings:
        for row in sq.sample_search(treatment=s, single_cell_only=True):
            sc.setdefault(row.sample, row)

for r in sorted(sc.values(), key=lambda r: r.cells or 0, reverse=True)[:5]:
    print(r.sample, r.study_accession, r.treatment, r.cells, r.unfiltered)
```

`single_cell_only` filters on the server, so `total` counts only flagged
samples. It logs a warning that unscored samples are absent. `cells` is the
number of matrix columns. If `unfiltered` is true, the columns include all
barcodes, and `cells` is too high.

From here, `sq.get(row.study_accession)` opens the study behind any row, and
`SeqoutListCounts` reads its matrices.

## Query read-derived quality metrics

`single_cell()` and `microbes()` return the quality metrics that the screen of the raw reads measured:

```python
with connect() as sq:
    # Query single-cell metrics for a study
    sc_metrics = sq.single_cell("GSE168652")
    for sample in sc_metrics:
        print(sample.sample_accession, sample.cells, sample.sex_verdict)
```

To list all the microbial detections, also those below the report thresholds, call `microbes()`:

```python
with connect() as sq:
    detections = sq.microbes("GSM5155196", kind="viral")
    for d in detections:
        print(d.organism, d.n_unitigs, d.max_breadth_frac)
```

`single_cell_status()` says whether a study is single-cell at all, and on
what evidence. `single_cell_summary()` is the study-level rollup
(cells, runs scanned, microbes measured). Both return one row, or none for an
accession the Pentimento does not know. `single_cell_studies()` lists every
study with single-cell evidence. `data` picks what a study must carry, by its
`kind`: `"matrix"` (a parsed counts matrix), `"fastq"` (linked reads),
`"both"`, or `"any"`, which logs a warning when reads-only studies come back:

```python
with connect() as sq:
    sq.single_cell_status("GSE168652")[0].kind  # "matrix_and_reads"
    sq.single_cell_summary("GSE168652").to_df()
    sq.single_cell_studies(data="matrix", min_evidence=2, limit=100)
```

## Read counts matrices

`SeqoutListCounts` finds the processed supplementary files of a study, downloads them, and reads them into matrices. It needs the `counts` extra.

The manifest lists the files and downloads nothing:

```python
from seqout import SeqoutListCounts

counts = SeqoutListCounts("GSE297547")
manifest = counts.manifest()
```

`matrix()` downloads one unit and reads it into a `CountMatrix` (`X`, `obs`, `var`). `anndata()` returns an `AnnData`. Pass `sample="first"` to read the first preferred unit:

```python
# Parse a specific sample unit into a CountMatrix (cells by genes)
mat_sample = counts.matrix(sample="GSM8994520")

# Or read directly as an AnnData object (pass sample="first" for the first preferred unit)
adata_sample = counts.anndata(sample="GSM8994520")

# Download and concatenate all preferred matrices in the study
adata_cohort = counts.anndata()

# Features are named by gene name by default; raw IDs stay in .var["gene_id"].
# Pass gene_names=False to keep the raw feature identifiers as var_names.
adata_ids = counts.anndata(sample="GSM8994520", gene_names=False)
```

`gene_names=True` (the default) uses the gene-name column of the files (`gene_name`, `symbol`, or `gene_names`) and keeps the original identifier in `.var["gene_id"]`. Features with no name keep their identifier. `modalities()` and `pool_counts()` take the same argument.

A multimodal study has paired RNA/ADT/HTO GSM units, 10x Multiome feature classes, or a MuData `.h5mu` file. `modalities()` returns `{modality: AnnData}` on the shared cells. `native()` returns the native object of the container when there is one:

```python
mods = counts.modalities(sample="GSM8994520")   # {"rna": AnnData, "adt": AnnData}
raw_obj = counts.native(sample="GSM8994520:rna_C001")
```

ATAC and multiome studies deposit fragments files. `fragments()` lists them and
downloads them (plus any deposited `.tbi`/`.tbi.gz` index) with `download=True`, or pass `fragments=True` to `anndata()`:

```python
frags = SeqoutListCounts("GSE156478").fragments(sample="GSM5065524", download=True)
frags.loc[0, "path"]
```

A download also adds `cells`. When the study deposits a per-cell table, each
entry holds the cells the table names, indexed by the barcode in the file:

```python
frags = SeqoutListCounts("GSE184462").fragments(sample="GSM5589382", download=True)
frags.loc[0, "cells"]["cell type"].value_counts()
```

When a Visium or SpaceRanger sample deposits `tissue_positions*`,
`scalefactors_json.json` and `tissue_lowres_image.png`, `anndata()` populates
both `adata.obsm["spatial"]` and `adata.uns["spatial"][library_id]`:

```python
vis = SeqoutListCounts("GSM8881930").anndata()
vis.obsm["spatial"].shape, list(vis.uns["spatial"])
```

The study's sample-level covariates are available as `design`, indexed by accession. A read of it costs no extra request, and the same values are broadcast onto `obs`:

```python
counts.design
```

`file_role()`, `group_key()` and `is_filtered()` are the file-name rules
`SeqoutListCounts` groups supplementary files by, exported for use before any
download: `file_role("GSM1_barcodes.tsv.gz")` is `"barcodes"`.

### Filter samples within a study

To select the samples of a study by harmonized metadata before you load them, call `samples()`:

```python
# Identify liver samples with at least 1000 cells
liver_samples = counts.samples(tissue="liver", min_cell_count=1000)

# Load the first matching sample matrix
adata_liver = counts.matrix(sample=liver_samples["unit"].iloc[0])
```

### Concatenate sample matrices

To join matrices on their shared genes, use `bind_counts()`. `max_cells` sets the maximum number of cells from each matrix, and `seed` makes the sample repeatable:

```python
from seqout import bind_counts

merged_adata = bind_counts(counts.matrices(), max_cells=1200, seed=0)
```

### Bulk studies

Bulk series work the same way. Per-sample count files read as one observation each, so
`anndata()` returns samples by genes with the study's sample characteristics in `obs`:

```python
counts = SeqoutListCounts("GSE135251")   # 216 bulk liver samples, htseq-count output
adata = counts.anndata()                 # (216, 64253)
adata.obs[["group in paper", "fibrosis stage", "nas score"]].head()
```

`counts.design` returns the same characteristics as a DataFrame, one row per sample,
and reads no matrix. That is the design table a differential-expression model needs:

```python
from pydeseq2.dds import DeseqDataSet
from pydeseq2.ds import DeseqStats

adata.obs["condition"] = adata.obs["group in paper"].astype(str)
sub = adata[adata.obs["condition"].isin(["control", "NASH_F4"])].copy()
sub = sub[:, sub.X.sum(axis=0) >= 10].copy()   # DESeq2's usual pre-filter

dds = DeseqDataSet(adata=sub, design="~condition")
dds.deseq2()
res = DeseqStats(dds, contrast=["condition", "NASH_F4", "control"])
res.summary()
```

htseq and STAR summary rows (`__no_feature`, `N_unmapped`, and the rest) are dropped
during the read, so they never reach the library-size estimate.

### Annotate cell clusters

`quick_annotation()` labels clusters from a dictionary of marker genes for each cell type:

```python
from seqout import quick_annotation

markers = {
    "neuron": ["NEUROD2", "TBR1"], 
    "microglia": ["CX3CR1", "C1QA"]
}

# Generate cluster predictions
labels = quick_annotation(adata, adata.obs["leiden"], markers)

# Apply predictions to the AnnData object
adata.obs["celltype"] = labels[adata.obs["leiden"].astype(str)].to_numpy()
```

`labels.attrs["scores"]` keeps the raw scores.

## Download supplementary and alignment files

To download the processed files of a study, look at the list and call `download_project_supplementary_data()`:

```python
from pathlib import Path

with connect() as sq:
    dataset = sq.get("GSE168652")
    files_list = dataset.supplementary

    # Download supplementary files to disk
    sq.download_project_supplementary_data(dataset.meta, Path("downloads/"))
```

The `bams` property lists the submitted BAM files, and `download_bams()` downloads them:

```python
from pathlib import Path

with connect() as sq:
    bams = sq.get("ERP117016").bams
    print(f"Openly readable files: {len(bams.openly_readable)}")

    # Download openly readable BAMs and output commands for requester-pays files
    sq.download_bams("ERP117016", Path("bams/"))
```

## Lower-level API methods

The `Dataset` class calls lower-level API methods. You can also call them yourself, one endpoint each:

```python
with connect() as sq:
    meta = sq.fetch_project_metadata("GSE12345")
    samples = sq.fetch_samples("GSE12345")
    experiments = sq.fetch_study_experiments("SRP123456")
    runs = sq.fetch_study_runs("SRP123456", full=True)
    exp_runs = sq.fetch_experiment_runs("SRX10306523")
    study_id = sq.resolve_study("SRR13711483")
```

## Work with the Parquet backend

The Parquet backend has the same method names and returns the same models as the REST API backend. The code that uses the results does not change:

```python
from seqout import connect

with connect(backend="parquet") as pq:
    pq.set_source("https://seqout.org/data")
    dataset = pq.get("GSE169470")
    runs = dataset.runs
```

`pq.tables()` lists the dump's tables. `registered` is
`True` only for tables created in the DuckDB session itself.

For the limits and the setup of the Parquet backend, see [Parquet Backend](parquet.md).

## Output formats and containers

API methods return Pydantic models. A list of records comes in a `BaseContainer`, which converts it to other formats:

```python
runs = sq.fetch_study_runs("SRP123456", full=True)

# Convert to a list of Python dictionaries
runs_dict = runs.to_dict()

# Convert to a pandas DataFrame
runs_df = runs.to_df()

# Export directly to a CSV file
runs.to_csv("runs.csv")
```

## Direct imports

You can also import the client classes:

```python
from seqout.clients.api import SeqoutAPIClient
from seqout.clients.parquet import SeqoutParquetClient
```
