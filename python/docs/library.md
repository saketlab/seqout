---
description: "The seqout Python library: metadata, search with filters, counts matrices, and file downloads."
---

# Python library

`seqout` can load study metadata from a study, sample, experiment, or run accession, search for studies, and build sample cohorts across studies. It can also map free-text labels to ontology terms and read processed counts matrices into `AnnData`. For the full signature of each method, see the [Reference](reference/index.md).

## Connect to a backend

`connect()` returns a client. The `backend` argument selects the data source:

```python
from seqout import connect

# Connect to the REST API backend (default)
sq = connect()

# Connect to the Parquet backend using DuckDB
pq = connect(backend="parquet")
```

The client is a context manager. Use a `with` block to close the client at the end of the block:

```python
from seqout import connect

with connect() as sq:
    results = sq.search("lung cancer", db="geo")
```

## Retrieve study datasets

`get()` takes a study, experiment, sample, run, or BioSample accession and returns a `Dataset`, with the linked records from the other archives already resolved.

```python
with connect() as sq:
    dataset = sq.get("GSE168652")

    dataset.meta          # Study-level metadata
    dataset.samples       # Per-sample metadata records
    dataset.experiments   # Library preparation metadata
    dataset.runs          # Sequencing run details and URLs
    dataset.pubs          # Associated publication records
    dataset.links         # Resolved accession mappings in other archives
    dataset.enriched      # Harmonised cell-level and sample-level metadata
    dataset.similar       # Nearest-neighbour studies in embedding space
    dataset.single_cell   # Per-sample Pentimento metrics and microbial flags
    dataset.fastqs        # One row for each FASTQ file, with its URL, size and checksum
    dataset.sample_table  # samples, enriched and single_cell joined on the sample
```

Fields load lazily. Each one sends its request on first access and caches the result. In `sample_table`, a column prefix names its source: `submitted.`, `enriched.`, or `pentimento.`.

`kind` and the parent accessions are plain attributes:

```python
dataset.kind      # Accession classification (e.g., series, study, sample, run)
dataset.project   # Mapped study or series accession
dataset.sra       # Parent SRA study accession
dataset.geo       # Parent GEO series accession
```

For a run, sample, or experiment accession, `detail` holds the attributes of that record:

```python
# Query detailed run metadata
run_detail = sq.get("SRR13927092").detail

# Query detailed sample metadata
sample_detail = sq.get("GSM5155196").detail
```

### Accession prefixes

`get()` accepts these accession types:

| Query accession | Accession type | Resolved study accession |
|---|---|---|
| `GSE168652`, `GSM5155196` | GEO Series, GEO Sample | Mapped GEO Series |
| `SRP310139`, `SRX10306523`, `SRS8447424`, `SRR13927092` | SRA Study, Experiment, Sample, Run | Mapped SRA Study |
| `ERP120447`, `SAMEA7015536` | ENA Study, BioSample | Mapped ENA Study |
| `PRJNA1458007` | BioProject | The study or series that the BioProject names |
| `DRP016022`, `DRX817961`, `DRR839815` | DDBJ Study, Experiment, Run | Mapped DDBJ Study |
| `CRA002740`, `CRX117570`, `CRR143507`, `HRA000925` | GSA Study, Experiment, Run, GSA-Human Study | Mapped GSA Study |
| `E-MTAB-16863`, `E-GEAD-657` | ArrayExpress/GEA Series | The series itself |

Microarray datasets have no sequencing runs. Their `runs` field is an empty container.

### Unmapped accessions

`project` raises a `SeqoutError` when the index has no parent record for the accession:

```python
sq.get("SAMD01591578").project
# SeqoutError: could not find the study that SAMD01591578 (a biosample) belongs to.
```

`get()` checks the accession format first and raises an error on a malformed accession without contacting the API.

## Search for studies

`search()` takes a text query, metadata filters, or both:

```python
with connect() as sq:
    results = sq.search("lung cancer", db="geo", organism="Homo sapiens")
    for r in results:
        print(r.accession, r.title, r.citation_count)
```

`search()` also accepts a `SearchParams` object:

```python
from seqout import SearchParams

params = SearchParams(q="lung cancer", db="geo", organism="Homo sapiens")
results = sq.search(params)
```

By default, `search()` reads every page and returns every match. Set `limit` to cap the number of records:

```python
# Retrieve all matches
results_all = sq.search("lung cancer", db="geo")

# Retrieve a maximum of 25 matches
results_limited = sq.search("lung cancer", db="geo", limit=25)
```

### Search filters

Filters are keyword arguments:

| Argument | Effect |
|---|---|
| `db` or `source` | Limits the search to one archive, such as `geo` or `sra`. |
| `organism` | Filters by scientific name, such as `Homo sapiens`. |
| `library_strategy`, `library_source`, `platform`, `instrument_model` | Filter by library and sequencer. |
| `assay_l1`, `assay_l2` | Filter by assay class and by assay. |
| `country`, `geo_country`, `geo_country_code`, `geo_country_code_iso2`, `geo_state`, `geo_district`, `geo_city`, `geo_postcode`, `geo_lat`, `geo_lng`, `geo_radius_km` | Filter by location. |
| `journal` | Filters by journal. |
| `multi_platform` | `True` keeps studies that used more than one platform. |
| `long_read` | `True` keeps studies with a PacBio or Oxford Nanopore experiment. |
| `date_from`, `date_to` | Filter by the release date of the study (`published_at`), as `yyyy-mm-dd`. |
| `published_after`, `published_before` | Filter by the same release date, on the `search/structured` index. |
| `pub_date_after`, `pub_date_before` | Filter by the publication date of the linked paper. |
| `sample_tissue`, `sample_disease`, `sample_cell_type` | Keep studies with at least one sample that has the value. |
| `single_cell` | `True` keeps the studies that seqout classifies as single-cell. |
| `microbes` | `"found"` keeps screened studies with a detection. `"none"` keeps screened studies with no detection. |

The `microbes` filter costs one request per result. It stops after 200 results and warns if more remain.

> [!WARNING]
> `library_source` does not combine with `assay_l1`, `assay_l2`, or any `geo_*` filter. The two groups use different indexes.

### Structured searches

A query is a structured search when it contains uppercase operators (`AND`, `OR`, `NOT`), parentheses `()`, or a `*` wildcard at the end of a word:

```python
results = sq.search('("aging" OR "aged") (gut OR colon) immun*')
```

A structured search matches the terms as written, with no synonyms and no spelling correction. `structured=True` gives the same behaviour to a query without operators:

```python
# Standard search with synonym expansion
sq.search("liver cancer")

# Exact term search
sq.search("liver cancer", structured=True)
```

### Term expansion

Seqout widens every query with synonyms from eight ontologies: `MONDO`, `MeSH`, `HGNC`, `CHEBI`, `UBERON`, `CL`, `EFO`, and `CVCL`. A search for `masld` also finds `nafld`.

Two arguments control this. `expand=False` turns expansion off. `exclude_ontology` leaves out the named sources:

```python
# The words as typed; same request as structured=True
sq.search("spinal muscular atrophy", expand=False)

# Expansion on, but without these two sources
sq.search("spinal muscular atrophy", exclude_ontology=["MeSH", "CVCL"])
```

A term listed in two ontologies stays in the expansion while either one is enabled. Unknown ontology names raise an error up front.

The `search/structured` filters (`assay_l1`, `geo_*`, and others) never expand. Combining them with an ontology name is an error.

### Case-sensitive search

By default, `"LINE"` also matches "cell line". With `case_sensitive=True`, a study matches only if its title or summary contains each query word whole and in the same case:

```python
sq.search("LINE", case_sensitive=True)
```

Operators and a trailing `*` still work. Spelling correction does not. The `search/structured` filters (`assay_l1`, `geo_*`, and others) have no case-sensitive mode and raise an error with `case_sensitive`.

### Search with a sentence

`search_nl()` accepts a plain English sentence. Seqout reads it as a query plus filters, then searches. The result's `.parsed` attribute shows that reading:

```python
with connect() as sq:
    hits = sq.search_nl("human PBMC 10x from 2023", limit=5)
    hits.parsed["filters"]  # {'organism': ['Homo sapiens'], 'year_from': 2023}
    hits.parsed["q"]        # 'pbmc 10x'

    # parse only, no search
    sq.search_nl("mouse liver ATAC after 2022", dry_run=True).parsed
```

Check `.parsed` before trusting the results. Words that match no filter stay in `q`. Seqout warnings surface as Python warnings.

Negations such as "excluding mouse" are not applied. The client warns instead, and the unwanted rows must be removed by hand. `search_nl()` also stops at one page of 200 rows. For more, pass the parsed filters to `search()`.

### Sort search results

`sortby` sets the sort key: `"citations"`, `"journal"`, or `"year"`. `order` sets the direction: `"desc"` or `"asc"`.

```python
results = sq.search("hepatocellular carcinoma", sortby="citations", order="desc")
```

### Count matches by facet

`search_facets()` breaks down every match of a query by organism, country, library strategy, library source, instrument, platform, and journal. No result pages are read.

Rows have four columns: `facet`, `value`, `count`, and `score` (the summed match rank). The result also carries `total` and `max_rank`. To narrow the counted set, pass any of `db`, `organism`, `country`, `library_strategy`, `library_source`, `instrument_model`, `platform`, `journal`, `multi_platform`, `case_sensitive`, `year_from`, and `year_to`.

`search_suggest()` returns spelling corrections for a query that found nothing.

```python
with connect() as sq:
    f = sq.search_facets("liver cancer", organism="Homo sapiens")
    f.total
    f.to_df().query("facet == 'library_strategy'")

    sq.search_suggest("livre cancr")[0].corrected_query  # "liver cancer"
```

### List filter values

Filters match exact values. The `list_*` methods return the accepted values, each with a count. `list_centers()` is the exception: `center` is not a search filter. Filter the results on their `center_name` field instead.

| Method | Returns |
|---|---|
| `list_organisms(common_names=False)` | Organisms. |
| `list_assays(country=None)` | Both assay levels, in a `level` column. |
| `list_platforms()` | Platforms, with counts per archive. |
| `list_library_strategies()` | Library strategies. |
| `list_instrument_models()` | Instrument models. |
| `list_journals(limit=500)` | Journals. `limit` accepts 1 to 5000. |
| `list_centers(limit=500)` | Submitting centres. `limit` accepts 1 to 5000. |
| `list_sample_values(column=None, limit=50)` | The 17 harmonised sample columns of `sample_search()` and their top values. |

### Other lookups

| Method | Returns |
|---|---|
| `search_investigators()` | Senior authors (or all authors) of the studies that match a query, ranked. |
| `similar()` | Nearest-neighbour studies in embedding space. |
| `convert()` | Linked accessions in other archives, for a batch of accessions. |
| `tissue_microbes()` | Microbial detection rates by tissue, across the whole corpus. |
| `last_updated()` | The last update time of each archive. |

Each returns a container with `to_df()`. Like `search()`, they work only on the REST API backend.

## Explore ontology mappings

Search expansion draws its synonyms from an ontology graph, where `"masld"` and `"nonalcoholic fatty liver disease"` are one concept. `ontology()` returns the synonyms and identifiers that the graph holds for a term:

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

`ontology()` returns `None` for a term the graph does not contain. `max_hops` (1 to 4, default 2) sets how many edges the synonym search follows, and `children=False` skips the child lookup for a faster answer:

```python
sq.ontology("breast cancer", children=False)
```

### Map a metadata column to ontology identifiers

Metadata tables hold free text such as `"T cell"`, `"hepatocyte"`, or `"HeLa"`. `map_to_ontology()` looks up each label in the ontology graph and writes the CURIEs to a new `<column>_ontology_id` column:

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

Unknown labels and empty cells become NA. By default a label gets only its own identifiers. With `use_synonyms=True`, a label without identifiers borrows them from a synonym within `max_hops` edges (default 1). Synonym links can reach a narrower concept: `"t cell"` links to `"immature t cell"`.

Each distinct label costs one request.

### Match deposited labels to an ontology

`map_to_ontology()` needs labels the graph already contains, and deposited cell-type labels such as `"CD14 Mono"`, `"CD4 TCM"`, or `"12_B cells"` rarely are. `match_ontology()` tries three steps for each label:

1. Look up the label as written.
2. Rewrite the label toward the ontology's wording and look it up again.
3. Search for the label by name.

The `match` column records which step succeeded:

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

| `match` | Meaning |
|---|---|
| `"exact"` | The graph contains the label as written. |
| `"normalised"` | The graph contains the rewritten label. |
| `"fuzzy"` | The name search returned this term as the closest name. |
| `"partial"` | The match ignores words that have no ontology term, such as `GZMB` above. |

`score` is the fraction of words the label and the term share. A close name is not always the right cell type. Review the `"fuzzy"` and `"partial"` rows before relying on them.

Always set `ontology`. Without it, a gene symbol can claim a label: HGNC maps `"HSPC"` to a heat shock protein.

Expect a few hundred labels to take several minutes. Each label costs at least three requests, and the API allows 100 per minute.

`search_ontology("plasmacytoid dendritc", ontology="CL")` runs only the name search.

## Find publications and authors

`paper()` and `author()` find studies from a publication or a person. `classify()`, `summaries()`, and `citations()` work on known accessions:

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

## Browse corpus-wide collections

A collection is a curated set of studies, such as all spatial studies. Each one has a `*_summary` method for corpus totals, `*_facets` for the values its filters accept, and `*_projects` for the studies themselves (`limit=None` reads every page):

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

## Build sample cohorts

`sample_search()` collects samples across all studies and requires at least one filter:

```python
with connect() as sq:
    cohort = sq.sample_search(
        organism="Homo sapiens", sex="female", tissue="liver", age_min_years=50
    )
    print(f"Matches found: {cohort.total}")
```

Filters accept ontology CURIEs. Samples annotated with a descendant term match too, unless `include_descendants=False`:

```python
sq.sample_search(disease_ontology_id="MONDO:0005061", include_descendants=False)
```

`microbe` keeps the samples whose reads contain that microbe:

```python
# Find liver samples containing hepatitis B virus sequences
hbv_samples = sq.sample_search(tissue="liver", microbe="HBV")
```

`microbe_detections()` expands a cohort to one row per sample, organism, and run. `validated_only=True` keeps only detections that pass the viral gate:

```python
from seqout import microbe_detections

microbe_detections(hbv_samples, validated_only=True)
```

`microbe_tier` (`"any"`, `"low_breadth"`, or `"high_breadth"`) narrows which detections count, and `microbe_exclude_background=True` drops reagent and skin background organisms.

`single_cell` sets how a sample qualifies as single-cell:

| Value | Rule |
|---|---|
| `"flag"` | Reads `assay_is_single_cell`. Most samples have no value for this field, and those samples are dropped. Same as `single_cell_only=True`. |
| `"assay"` | Reads the assay text. |
| `"either"` | Accepts a sample that passes either rule. |

```python
sq.sample_search(tissue="lung", single_cell="either", limit=100)
```

`"assay"` and `"either"` filter in the client, page by page. `total` therefore reflects the count before this filter. Passing both `single_cell` and `single_cell_only` is an error.

### Example: CAR-T in acute lymphoblastic leukaemia

Submitters spell the therapy as "CAR T" or "CAR-T". `treatment` matches a substring, and each spelling finds different samples. The code below searches both spellings and keeps each sample once:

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

`MONDO:0004967` is acute lymphoblastic leukaemia, and the search includes its subtypes. `sample_type` separates cell lines from patient samples:

```python
Counter(r.sample_type for r in cohort.values()).most_common()
patients = [r for r in cohort.values() if r.sample_type != "Cell Line"]
```

Some submitters name the CAR antigen in the `treatment` text:

```python
def target(text):
    text = (text or "").lower()
    return "CD19" if "cd19" in text else "CD22" if "cd22" in text else "not stated"

Counter(target(r.treatment) for r in patients).most_common()
```

`single_cell_only` keeps the samples whose `assay_is_single_cell` flag is set. Few of these samples record a disease. This query drops the disease filter:

```python
with connect() as sq:
    sc = {}
    for s in spellings:
        for row in sq.sample_search(treatment=s, single_cell_only=True):
            sc.setdefault(row.sample, row)

for r in sorted(sc.values(), key=lambda r: r.cells or 0, reverse=True)[:5]:
    print(r.sample, r.study_accession, r.treatment, r.cells, r.unfiltered)
```

Here `total` counts flagged samples only, because Seqout applies `single_cell_only` itself. The client logs a warning about the unflagged samples it leaves out.

`cells` is the number of matrix columns. Treat it with care when `unfiltered` is `True`: those columns include every barcode, with or without a cell.

`sq.get(row.study_accession)` opens the study behind any row, and `SeqoutListCounts` reads its matrices.

## Query read-derived quality metrics

`single_cell()` and `microbes()` return what the screen of the raw reads measured:

```python
with connect() as sq:
    # Query single-cell metrics for a study
    sc_metrics = sq.single_cell("GSE168652")
    for sample in sc_metrics:
        print(sample.sample_accession, sample.cells, sample.sex_verdict)
```

`microbes()` lists every microbial detection, including detections below the report thresholds:

```python
with connect() as sq:
    detections = sq.microbes("GSM5155196", kind="viral")
    for d in detections:
        print(d.organism, d.n_unitigs, d.max_breadth_frac)
```

Three methods work at the study level. `single_cell_status()` says whether a study is single-cell, and on what evidence. `single_cell_summary()` gives its totals: cells, runs scanned, and microbes measured. Both return a single row, or none if Pentimento has no record.

`single_cell_studies()` lists every study with single-cell evidence. Its `data` argument sets what a study must provide:

| Value | Requirement |
|---|---|
| `"matrix"` | A parsed counts matrix. |
| `"fastq"` | Linked reads. |
| `"both"` | A counts matrix and linked reads. |
| `"any"` | Either. The client logs a warning when the result includes studies with reads only. |

```python
with connect() as sq:
    sq.single_cell_status("GSE168652")[0].kind  # "matrix_and_reads"
    sq.single_cell_summary("GSE168652").to_df()
    sq.single_cell_studies(data="matrix", min_evidence=2, limit=100)
```

## Read counts matrices

`SeqoutListCounts` finds the processed supplementary files of a study, downloads them, and reads them into matrices. It requires the `counts` extra. `manifest()` lists the files without downloading anything:

```python
from seqout import SeqoutListCounts

counts = SeqoutListCounts("GSE297547")
manifest = counts.manifest()
```

`matrix()` downloads one unit into a `CountMatrix` with `X`, `obs`, and `var`. `anndata()` returns an `AnnData` instead. To take the first preferred unit, pass `sample="first"`:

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

With `gene_names=True` (the default), features are named from the `gene_name`, `symbol`, or `gene_names` column of the files, and the original identifier moves to `.var["gene_id"]`. A feature with no name keeps its identifier. `modalities()` and `pool_counts()` take the same argument.

Multimodal studies arrive in three forms: paired RNA, ADT, and HTO GSM units, 10x Multiome feature classes, or a MuData `.h5mu` file. `modalities()` handles all three. It returns a `{modality: AnnData}` dictionary on the shared cells. For containers with a native object, `native()` returns it:

```python
mods = counts.modalities(sample="GSM8994520")   # {"rna": AnnData, "adt": AnnData}
raw_obj = counts.native(sample="GSM8994520:rna_C001")
```

### ATAC fragments

ATAC and multiome studies deposit fragments files. `fragments()` lists them, and with `download=True` it also fetches the files and any deposited `.tbi` or `.tbi.gz` index. `anndata(fragments=True)` attaches them to the `AnnData`:

```python
frags = SeqoutListCounts("GSE156478").fragments(sample="GSM5065524", download=True)
frags.loc[0, "path"]
```

A download also adds a `cells` column. If the study deposits a per-cell table, each entry holds that table's rows, indexed by the barcode used in the fragments file:

```python
frags = SeqoutListCounts("GSE184462").fragments(sample="GSM5589382", download=True)
frags.loc[0, "cells"]["cell type"].value_counts()
```

### Spatial samples

When a Visium or SpaceRanger sample deposits `tissue_positions*`, `scalefactors_json.json`, and `tissue_lowres_image.png`, `anndata()` fills both `adata.obsm["spatial"]` and `adata.uns["spatial"][library_id]`:

```python
vis = SeqoutListCounts("GSM8881930").anndata()
vis.obsm["spatial"].shape, list(vis.uns["spatial"])
```

### Sample covariates

`design` holds the study's sample-level covariates, indexed by accession. It costs no extra request, and `anndata()` copies the same values into `obs`:

```python
counts.design
```

### File-name rules

`SeqoutListCounts` groups supplementary files by name using `file_role()`, `group_key()`, and `is_filtered()`. These are exported and need no download: `file_role("GSM1_barcodes.tsv.gz")` returns `"barcodes"`.

### Filter samples within a study

`samples()` picks samples by harmonised metadata before any matrix is loaded:

```python
# Identify liver samples with at least 1000 cells
liver_samples = counts.samples(tissue="liver", min_cell_count=1000)

# Load the first matching sample matrix
adata_liver = counts.matrix(sample=liver_samples["unit"].iloc[0])
```

### Concatenate sample matrices

`bind_counts()` joins matrices on their shared genes. `max_cells` caps the cells taken from each matrix, and `seed` makes that subsample reproducible:

```python
from seqout import bind_counts

merged_adata = bind_counts(counts.matrices(), max_cells=1200, seed=0)
```

### Bulk studies

Bulk series use the same methods. Each per-sample count file becomes one observation. The result is a samples-by-genes `AnnData`, with the study's sample characteristics in `obs`:

```python
counts = SeqoutListCounts("GSE135251")   # 216 bulk liver samples, htseq-count output
adata = counts.anndata()                 # (216, 64253)
adata.obs[["group in paper", "fibrosis stage", "nas score"]].head()
```

`counts.design` (see [Sample covariates](#sample-covariates)) is the design table a differential expression model needs:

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

Summary rows from htseq and STAR (`__no_feature`, `N_unmapped`, and the like) are dropped on read. They never reach the library-size estimate.

### Annotate cell clusters

`quick_annotation()` labels clusters from a dictionary that maps each cell type to its marker genes:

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

`labels.attrs["scores"]` holds the raw scores.

## Download supplementary and alignment files

`dataset.supplementary` lists the processed files of a study, and `download_project_supplementary_data()` downloads them:

```python
from pathlib import Path

with connect() as sq:
    dataset = sq.get("GSE168652")
    files_list = dataset.supplementary

    # Download supplementary files to disk
    sq.download_project_supplementary_data(dataset.meta, Path("downloads/"))
```

`bams` lists the submitted BAM files. `download_bams()` downloads the openly readable ones. For the requester-pays ones, it logs a warning with their count and one example `aws s3 cp` command:

```python
from pathlib import Path

with connect() as sq:
    bams = sq.get("ERP117016").bams
    print(f"Openly readable files: {len(bams.openly_readable)}")

    # Download the openly readable BAMs; requester-pays files are reported, not fetched
    sq.download_bams("ERP117016", Path("bams/"))
```

## Call API endpoints directly

`Dataset` is built on lower-level methods that each call one API endpoint. Call them directly to fetch a single record type:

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

The Parquet backend has the same method names as the REST API backend. A method with no table in the dump, such as `search()` or `sample_search()`, raises `SeqoutError`. `fetch_samples()` returns archive-specific sample models instead of the API's sample list. `get()` and the study, experiment and run lookups work on both:

```python
from seqout import connect

with connect(backend="parquet") as pq:
    pq.set_source("https://seqout.org/data")
    dataset = pq.get("GSE169470")
    runs = dataset.runs
```

`pq.tables()` lists the tables in the dump. Its `registered` column is `True` only for tables created in the current DuckDB session.

For the setup and limits of the Parquet backend, see [Parquet Backend](parquet.md).

## Output formats and containers

API methods return Pydantic models. Multiple records arrive in a `BaseContainer`. It converts to dictionaries, DataFrames, and CSV:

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

The client classes can be imported directly, for example for type hints:

```python
from seqout.clients.api import SeqoutAPIClient
from seqout.clients.parquet import SeqoutParquetClient
```
