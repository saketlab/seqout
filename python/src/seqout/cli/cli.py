from __future__ import annotations

import argparse
import contextlib
import csv
import datetime
import functools
import io
import itertools
import json
import logging
import math
import os
import re
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal

import questionary
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table
from rich_argparse import RichHelpFormatter

from seqout.aria2 import install_aria2c
from seqout.cli.collections import add_parser as add_collection_parser
from seqout.cli.collections import cmd_collection
from seqout.cli.counts import add_parser as add_counts_parser
from seqout.cli.counts import cmd_counts
from seqout.cli.norm import (
    LABEL_FIELDS,
    SYS_PROMPT,
    EngineError,
    SampleRecord,
    autodetect_engine,
    build_records,
    engine_from_base_url,
    hf_repo_is_private,
    hf_token_from_env,
    make_engine,
    parse_labels,
    parse_model_spec,
    set_hf_token,
)
from seqout.cli.save import FORMATS, save_rows
from seqout.cli.tables import TABLES, cmd_table, show_table
from seqout.cli.tables import add_parsers as add_table_parsers
from seqout.clients.parquet import (
    _ALL_PARQUET_FILES,
    SeqoutParquetClient,
)
from seqout.constants import ONTOLOGIES, PARQUET_DUMP_BASE_URL
from seqout.dataset import (
    _ACCESSION_TABLE,
    _EXP_PREFIXES,
    _GEO_PREFIXES,
    _RUN_PREFIXES,
    _SAMPLE_PREFIXES,
    _STUDY_PREFIXES,
    dump_records,
    flatten_records,
)
from seqout.models.api_models import (
    ExperimentSample,
    RunFile,
    SearchCorrection,
    SearchResult,
    StudyExperimentsResult,
    StudyRunsResult,
    StudyRunsResults,
)
from seqout.models.parquet_models import GeoSample
from seqout.search_plan import MICROBE_SCAN, apply_plan, keep_studies, plan_search
from seqout.seqout import connect_to_seqout

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from rich.style import StyleType

    from seqout.clients.api import SeqoutAPIClient
    from seqout.utils import StudyRunDownloadMode

# projects, plus the three child shapes the default command resolves. No runs
VALID_PREFIXES = (*_GEO_PREFIXES, *_STUDY_PREFIXES, "GSM", "SRS", "SRX")


def _accession(value: str) -> str:
    accession = value.strip()
    if not accession.upper().startswith(VALID_PREFIXES):
        raise argparse.ArgumentTypeError(
            f"invalid accession '{value}': must start with one of "
            f"{', '.join(VALID_PREFIXES)} (e.g. GSE12345)"
        )
    return accession


DateRange = tuple[datetime.date | None, datetime.date | None]
_YEAR_DIGITS = 4


def _date_bound(s: str, *, is_end: bool) -> datetime.date | None:
    """Parse one date bound. A yyyy expands to Jan 1 or Dec 31 by side."""
    s = s.strip()
    if not s:
        return None
    try:
        return datetime.datetime.strptime(s, "%d-%m-%Y").date()  # noqa: DTZ007
    except ValueError:
        pass
    if s.isdigit() and len(s) == _YEAR_DIGITS:
        y = int(s)
        return datetime.date(y, 12, 31) if is_end else datetime.date(y, 1, 1)
    raise argparse.ArgumentTypeError(f"invalid date '{s}': use dd-mm-yyyy or yyyy")


def _date_range(value: str) -> DateRange:
    """Parse a date token or DATE:DATE range to (from, to)."""
    lo, sep, hi = value.partition(":")
    if not sep:  # bare token spans its full granularity (a year, or one day)
        return (_date_bound(lo, is_end=False), _date_bound(lo, is_end=True))
    lo_d, hi_d = _date_bound(lo, is_end=False), _date_bound(hi, is_end=True)
    if lo_d and hi_d and lo_d > hi_d:
        raise argparse.ArgumentTypeError(f"date range start {lo_d} is after end {hi_d}")
    return (lo_d, hi_d)


def _run_download(args: argparse.Namespace) -> None:
    parquet = args.parquet is not None
    source = args.parquet or None
    show = not getattr(args, "quiet", False)
    if args.supplementary:
        cmd_download_supplementary(
            args.accession, args.out, parquet=parquet, source=source, progress=show
        )
    elif args.sample_supplementary:
        cmd_download_sample_supplementary(
            args.accession, args.out, parquet=parquet, source=source, progress=show
        )
    elif args.runs_mode:
        cmd_download_runs(
            args.accession,
            args.out,
            args.runs_mode,
            parquet=parquet,
            source=source,
            progress=show,
        )
    elif sys.stdin.isatty() and sys.stdout.isatty():
        cmd_download_interactive(
            args.accession, args.out, parquet=parquet, source=source
        )
    else:  # non-interactive keeps the scriptable metadata-JSON default
        cmd_download(args.accession, args.out, parquet=parquet, source=source)


def _add_parquet_flag(p: argparse.ArgumentParser) -> None:
    """Add the shared --parquet backend switch to a subcommand."""
    p.add_argument(
        "--parquet",
        nargs="?",
        const="",
        default=None,
        metavar="SRC",
        help="read the Parquet dump, not the API. SRC is a URL or a local "
        "directory (default: the configured source)",
    )


class _HelpFormatter(RichHelpFormatter):
    """
    Help in the colours of the command output.

    The defaults of rich-argparse are fixed 256-colour values (dark_orange,
    grey50). The named ANSI colours follow the theme of the terminal, so they
    stay readable on a light background.
    """

    styles: ClassVar[dict[str, StyleType]] = {
        **RichHelpFormatter.styles,
        "argparse.groups": "bold green",
        "argparse.args": "bold cyan",
        "argparse.metavar": "cyan",
        "argparse.prog": "bold",
    }


class _Parser(argparse.ArgumentParser):
    """
    An ArgumentParser whose help Rich renders.

    Subparsers are built from the class of their parent, so each subcommand
    gets the same help style.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("formatter_class", _HelpFormatter)
        super().__init__(*args, **kwargs)


def main() -> None:
    """Run the `seqout` command."""
    try:
        _run()
    except BrokenPipeError:
        # a closed pipe (| head): the flush at exit must not fail too
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


def _run() -> None:
    parser = _Parser(
        prog="seqout",
        description="Search and download sequencing metadata from seqout.org.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {version('seqout')}"
    )
    parser.add_argument(
        "--enriched",
        type=_accession,
        metavar="ACCESSION",
        help=(
            "show the LLM-enriched sample metadata of an accession. "
            "Same as `seqout enrichment ACCESSION`"
        ),
    )
    parser.add_argument(
        "--norm",
        type=_accession,
        metavar="ACCESSION",
        help=(
            "normalise the sample metadata of an accession with a local model "
            f"({', '.join(VALID_PREFIXES)})"
        ),
    )
    parser.add_argument(
        "--model",
        metavar="ENGINE/MODEL",
        help=(
            "the model for --norm. ENGINE is ollama, llamacpp or lmstudio "
            "(default: ollama/hf.co/saketlab/seqoutlm-1B-GGUF)"
        ),
    )
    parser.add_argument(
        "--port",
        type=int,
        metavar="PORT",
        help=(
            "the port of the local model server. A server on this port is "
            "used. If there is none, --model starts on it "
            "(default: 8080 llamacpp, 1234 lmstudio, 11434 ollama)"
        ),
    )
    parser.add_argument(
        "--base-url",
        metavar="URL",
        help=(
            "use the OpenAI-compatible server at URL, e.g. http://host:8080/v1. "
            "No server is started. Overrides --model and --port"
        ),
    )

    sub = parser.add_subparsers(dest="command", metavar="COMMAND", title="Commands")

    p_show = sub.add_parser(
        "show",
        help="show the samples or experiments of a study",
        description=(
            "Show the samples of a GEO or ArrayExpress study, or the "
            "experiments of an SRA or ENA study."
        ),
    )
    p_show.add_argument(
        "accession",
        help="a study accession, e.g. GSE12345, SRP123456, E-MTAB-1234",
    )
    _add_parquet_flag(p_show)

    p_pmid = sub.add_parser(
        "pmid",
        help="list the studies linked to a paper (PMID or DOI)",
        description="List the studies linked to a PubMed ID or a DOI.",
    )
    p_pmid.add_argument(
        "id", help="a PubMed ID, e.g. 34764296, or a DOI, e.g. 10.xxxx/..."
    )
    _add_parquet_flag(p_pmid)

    p_author = sub.add_parser(
        "author",
        help="list the studies linked to an author",
        description="List the studies whose paper names the author.",
    )
    p_author.add_argument("name", help="the author name, e.g. 'Saket Choudhary'")
    _add_parquet_flag(p_author)

    p_dl = sub.add_parser(
        "download",
        help="download the metadata, supplementary files or run files of an accession",
        description=(
            "Write the metadata of a study (JSON and CSV) or of a sample (JSON). "
            "With a flag, download files and write no metadata."
        ),
    )
    p_dl.add_argument("accession", help="a study or sample accession")
    p_dl.add_argument(
        "-o",
        "--out",
        metavar="PATH",
        help="the file or directory for metadata (default: ./ACCESSION.json), "
        "or the directory for files (default: ./ACCESSION/)",
    )
    g = p_dl.add_mutually_exclusive_group()
    g.add_argument(
        "--supplementary",
        action="store_true",
        help="download the supplementary files of the study",
    )
    g.add_argument(
        "--sample-supplementary",
        dest="sample_supplementary",
        action="store_true",
        help="download the supplementary files of each sample (GEO series or GSM)",
    )
    for flag, mode in [
        ("--fastq", "fastq"),
        ("--sra", "sra"),
        ("--sra-lite", "sra_lite"),
    ]:
        g.add_argument(
            flag,
            dest="runs_mode",
            action="store_const",
            const=mode,
            help=(f"download the run files of a study (SRP, PRJ) in {mode} format"),
        )
    p_dl.add_argument(
        "-q",
        "--quiet",
        "--no-progress",
        dest="quiet",
        action="store_true",
        help="show no download progress",
    )
    _add_parquet_flag(p_dl)

    p_bams = sub.add_parser(
        "bams",
        help="list or download the submitted BAM files of a study",
        description=(
            "List the BAM files that the submitter aligned, and download them "
            "with -o. For the reads, use `seqout fastqs`. Most BAM files are in "
            "requester-pays storage, which an anonymous client cannot read."
        ),
    )
    p_bams.add_argument(
        "accession",
        help="a study accession, or the accession of one of its samples or runs",
    )
    p_bams.add_argument(
        "-o",
        "--out",
        type=Path,
        metavar="DIR",
        help="download the open files into DIR (default: list the files)",
    )
    p_bams.add_argument(
        "--save-to",
        dest="save_to",
        type=Path,
        metavar="FILE",
        help="write every row, with its URLs and checksums, to FILE and "
        f"download nothing ({FORMATS})",
    )
    p_bams.add_argument(
        "-m",
        "--max",
        dest="max_rows",
        type=int,
        default=20,
        metavar="N",
        help="rows to list (default: 20). A download gets every file",
    )

    add_collection_parser(sub)
    add_counts_parser(sub)
    add_table_parsers(sub)

    p_onto = sub.add_parser(
        "onto",
        help="look up terms in the ontology graph that the search uses",
        description=(
            "Show how a keyword search expands a term. A query for 'masld' "
            "also finds 'nonalcoholic fatty liver disease', because the graph "
            "links them. For each term, the command prints the source "
            "identifiers, the synonyms and the child terms."
        ),
    )
    p_onto.add_argument(
        "terms", nargs="+", help="one or more terms, e.g. liver 'HPV16'"
    )
    p_onto.add_argument(
        "--hops",
        dest="max_hops",
        type=int,
        default=2,
        metavar="N",
        help="synonym links to follow, 1 to 4 (default: 2)",
    )
    p_onto.add_argument(
        "--no-children",
        dest="children",
        action="store_false",
        help="do not list the child terms. This is much faster",
    )
    p_onto.add_argument(
        "-m",
        "--max",
        dest="max_rows",
        type=int,
        default=25,
        metavar="N",
        help="synonyms and child terms to list for each term (default: 25)",
    )

    p_search = sub.add_parser(
        "search",
        help="search the studies by text and filters",
        description=(
            "Search the studies of GEO, SRA, ENA, ArrayExpress, GSA, DRA and "
            "GEA by text and filters."
        ),
    )
    p_search.add_argument(
        "query",
        nargs="?",
        help='the search text, e.g. "lung cancer single cell". Optional with '
        "a filter (-O, -S, -P, -C, -d or --db)",
    )
    p_search.add_argument(
        "--db",
        choices=["geo", "sra", "arrayexpress", "ena", "gsa", "dra", "gea"],
        help="search one archive only (default: all)",
    )
    p_search.add_argument(
        "-O",
        "--organism",
        metavar="NAME",
        help='keep one organism, by its exact scientific name, e.g. "Homo sapiens"',
    )
    p_search.add_argument(
        "-S",
        "--strategy",
        dest="library_strategy",
        nargs="+",
        metavar="STRATEGY",
        help="keep these library strategies, e.g. RNA-Seq ATAC-seq (GEO and SRA only)",
    )
    p_search.add_argument(
        "-P",
        "--platform",
        nargs="+",
        metavar="PLATFORM",
        help="keep these sequencing platforms, e.g. ILLUMINA (GEO and SRA only)",
    )
    p_search.add_argument(
        "-C",
        "--source",
        dest="library_source",
        nargs="+",
        metavar="SOURCE",
        help="keep these library sources, e.g. GENOMIC TRANSCRIPTOMIC (SRA only)",
    )
    p_search.add_argument(
        "--country",
        nargs="+",
        metavar="NAME",
        help="keep these countries, e.g. Japan",
    )
    p_search.add_argument(
        "--journal",
        nargs="+",
        metavar="NAME",
        help="keep these journals of the linked paper, e.g. Nature",
    )
    p_search.add_argument(
        "--instrument",
        dest="instrument_model",
        nargs="+",
        metavar="MODEL",
        help='keep these instruments, e.g. "Illumina NovaSeq 6000"',
    )
    p_search.add_argument(
        "--multi-platform",
        dest="multi_platform",
        action="store_true",
        help="keep the studies that used two or more platforms",
    )
    p_search.add_argument(
        "--long-read",
        dest="long_read",
        action="store_true",
        help="keep the studies with a PacBio or Oxford Nanopore experiment",
    )
    p_search.add_argument(
        "--single-cell",
        dest="single_cell",
        action="store_true",
        help="keep the studies that seqout calls single-cell",
    )
    p_search.add_argument(
        "--microbes",
        choices=("found", "none"),
        help=(
            "keep the studies whose reads were screened for microbes. "
            "'found': a microbe was detected. 'none': no microbe was detected. "
            "Each result needs one lookup: a broad query is slow"
        ),
    )
    p_search.add_argument(
        "--nl",
        dest="natural_language",
        action="store_true",
        help="let the server read the query as one English sentence",
    )
    p_search.add_argument(
        "--assay",
        dest="assay_l2",
        metavar="ASSAY",
        help="keep one assay, e.g. RNA-seq, ATAC-seq or ChIP-seq",
    )
    p_search.add_argument(
        "--assay-class",
        dest="assay_l1",
        metavar="CLASS",
        help="keep one assay class, e.g. Transcriptomic",
    )
    p_search.add_argument(
        # --no-expand is the website alias for exact terms.
        "--exact",
        "--no-expand",
        dest="structured",
        action="store_true",
        help="read the query as a boolean expression with exact terms and no "
        'ontology expansion. It takes (), "", *, OR, AND and NOT',
    )
    p_search.add_argument(
        "--exclude-ontology",
        dest="exclude_ontology",
        action="append",
        choices=ONTOLOGIES,
        metavar="NAME",
        help="do not expand terms with this ontology. Repeat it for more. "
        f"One of: {', '.join(ONTOLOGIES)}",
    )
    p_search.add_argument(
        "--case-sensitive",
        dest="case_sensitive",
        action="store_true",
        help="match the case of the query words in the title or summary: "
        '"LINE" does not match "cell line"',
    )
    p_search.add_argument(
        "-o",
        "--saveto",
        dest="save_to",
        type=Path,
        metavar="FILE",
        help=f"write the results to FILE and show no pages ({FORMATS})",
    )
    p_search.add_argument(
        "--sort",
        dest="sortby",
        choices=["citations", "journal", "year"],
        help="sort the results by this field",
    )
    p_search.add_argument(
        "-p",
        "--page-size",
        dest="limit",
        type=int,
        default=20,
        metavar="N",
        help="results on each page of the interactive view (default: 20)",
    )
    p_search.add_argument(
        "-d",
        "--date",
        dest="date_range",
        type=_date_range,
        metavar="DATE[:DATE]",
        help="keep a date or a date range (dd-mm-yyyy or yyyy), e.g. 2020, "
        "15-08-2020, 2018:2022, 01-06-2018:31-12-2022, :2022",
    )
    p_search.add_argument(
        "-m",
        "--max",
        dest="max_results",
        type=int,
        default=None,
        metavar="N",
        help="stop after N results (default: no limit)",
    )

    # generic convert covers ArrayExpress/GEA accessions
    p_conv = sub.add_parser(
        "convert",
        help=(
            "convert accessions to a related kind. Shortcuts: "
            "gse-to-srp, srr-to-gsm, pmid-to-gse and others"
        ),
        description="Convert accessions to the related accessions of another kind.",
    )
    p_conv.add_argument("accession", nargs="+", help="one or more accessions")
    p_conv.add_argument(
        "--to",
        dest="to_kind",
        required=True,
        choices=_CONVERT_TO_CHOICES,
        help="the kind to get, by level (study, experiment, sample, run) or by name",
    )
    p_conv.add_argument(
        "-o",
        "--saveto",
        dest="save_to",
        metavar="FILE",
        help="write the results to FILE",
    )
    _add_parquet_flag(p_conv)

    # source names in a-to-b commands are hints
    for name in _CONVERT_COMMANDS:
        tgt = name.split("-to-")[1].upper()
        # No help=: argparse then leaves the shortcuts out of `seqout --help`.
        p_c = sub.add_parser(
            name, description=f"Convert accessions to {tgt} accessions."
        )
        p_c.add_argument("accession", nargs="+", help="one or more accessions")
        p_c.add_argument(
            "-o",
            "--saveto",
            dest="save_to",
            metavar="FILE",
            help="write the results to FILE",
        )
        _add_parquet_flag(p_c)

    p_sim = sub.add_parser(
        "similar",
        help="list the studies most similar to a study",
        description=(
            "List the nearest studies of a GEO or SRA study, by precomputed "
            "embedding distance."
        ),
    )
    p_sim.add_argument("accession", help="a study accession, e.g. GSE126848, SRP123456")
    p_sim.add_argument(
        "-n",
        "--limit",
        type=int,
        default=10,
        metavar="N",
        help="studies to return, 1 to 100 (default: 10)",
    )
    p_sim.add_argument(
        "-o",
        "--saveto",
        dest="save_to",
        type=Path,
        metavar="FILE",
        help=f"write the results to FILE ({FORMATS})",
    )

    p_aria = sub.add_parser(
        "install-aria2c",
        help="install aria2c, so that a download uses several connections",
        description=(
            "Download a static aria2c for this machine into the data directory "
            "of seqout. A download then opens several connections to each file. "
            "The archive must match a pinned sha256 before it is unpacked."
        ),
    )
    p_aria.add_argument(
        "--force",
        action="store_true",
        help="install again when aria2c is already there",
    )

    p_pq = sub.add_parser(
        "parquet",
        help="use the Parquet dump: download it, query it or show a study",
        description=(
            "Use the Parquet dump of seqout: download it, run SQL on it, or "
            "show a study from it."
        ),
    )
    pq_sub = p_pq.add_subparsers(
        dest="pq_command", metavar="COMMAND", title="Commands", required=True
    )

    pq_dl = pq_sub.add_parser(
        "download",
        help="download the Parquet files to a directory",
        description="Download the Parquet files of seqout to a local directory.",
    )
    pq_dl.add_argument(
        "output_dir",
        type=Path,
        help="the directory for the Parquet files",
    )
    pq_dl.add_argument(
        "--files",
        nargs="*",
        choices=list(_ALL_PARQUET_FILES),
        default=_ALL_PARQUET_FILES,
        metavar="NAME",
        help="the files to download, e.g. geo_series sra_runs (default: all)",
    )
    pq_dl.add_argument(
        "--with-pbar",
        action="store_true",
        help="show a progress bar",
    )
    pq_dl.add_argument(
        "--num-workers",
        type=int,
        default=None,
        metavar="N",
        help="files to download at the same time",
    )
    pq_dl.add_argument(
        "--source",
        default=None,
        help="the base URL of the files (default: the configured source)",
    )

    pq_query = pq_sub.add_parser(
        "query",
        help="run SQL on the Parquet files",
        description=(
            "Run one SQL query on the Parquet files. "
            "The name of a table is the name of its file."
        ),
    )
    pq_query.add_argument(
        "--source",
        default=None,
        help="a URL or a local directory with the Parquet files "
        "(default: the configured source, or the dump on seqout.org)",
    )
    pq_query.add_argument(
        "sql",
        help='the SQL query, e.g. "SELECT * FROM unified_metadata LIMIT 5"',
    )
    pq_query.add_argument(
        "--csv",
        action="store_true",
        help="print CSV, not a table",
    )
    pq_query.add_argument(
        "-n",
        "--limit",
        type=int,
        default=50,
        metavar="N",
        help="rows to show (default: 50)",
    )

    pq_show = pq_sub.add_parser(
        "show",
        help="show a study, its samples or its experiments from the Parquet files",
        description=(
            "Show the metadata of a study from the Parquet files, or its "
            "samples or experiments."
        ),
    )
    pq_show.add_argument(
        "--source",
        default=None,
        help="a URL or a local directory with the Parquet files "
        "(default: the configured source, or the dump on seqout.org)",
    )
    pq_show.add_argument(
        "accession",
        help="a study accession, e.g. GSE12345, SRP123456, PRJDB13493",
    )
    pq_show.add_argument(
        "--samples",
        action="store_true",
        help="show the samples (GEO and ArrayExpress only)",
    )
    pq_show.add_argument(
        "--experiments",
        action="store_true",
        help="show the experiments (SRA and ENA only)",
    )

    pq_source = pq_sub.add_parser(
        "set-source",
        help="set the default Parquet source: a URL or a local directory",
        description="Save the Parquet source that query, show and download use.",
    )
    pq_source.add_argument(
        "source",
        help="a URL (https://host/path) or a local directory with the Parquet files",
    )

    args = parser.parse_args()

    subcommands = {
        "search": lambda: cmd_search(
            args.query,
            args.db,
            args.limit,
            args.sortby,
            args.max_results,
            args.date_range,
            args.organism,
            args.library_strategy,
            args.platform,
            args.library_source,
            args.save_to,
            args.country,
            args.journal,
            args.instrument_model,
            args.assay_l1,
            args.assay_l2,
            args.exclude_ontology,
            multi_platform=args.multi_platform,
            long_read=args.long_read,
            single_cell=args.single_cell,
            microbes=args.microbes,
            natural_language=args.natural_language,
            structured=args.structured,
            case_sensitive=args.case_sensitive,
        ),
        "similar": lambda: cmd_similar(args.accession, args.limit, args.save_to),
        "bams": lambda: cmd_bams(args.accession, args.out, args.max_rows, args.save_to),
        "onto": lambda: cmd_onto(
            args.terms, args.max_hops, args.max_rows, children=args.children
        ),
        "show": lambda: cmd_show(
            args.accession,
            parquet=args.parquet is not None,
            source=args.parquet or None,
        ),
        "pmid": lambda: cmd_pmid(
            args.id, parquet=args.parquet is not None, source=args.parquet or None
        ),
        "author": lambda: cmd_author(
            args.name, parquet=args.parquet is not None, source=args.parquet or None
        ),
        "convert": lambda: cmd_convert(
            args.accession,
            args.to_kind,
            args.save_to,
            parquet=args.parquet is not None,
            source=args.parquet or None,
        ),
        "download": lambda: _run_download(args),
        "install-aria2c": lambda: sys.stdout.write(
            f"{install_aria2c(force=args.force)}\n"
        ),
        "parquet": lambda: cmd_parquet(args),
        "collection": lambda: cmd_collection(args),
        "counts": lambda: cmd_counts(args),
    }
    if args.command in TABLES:
        cmd_table(args)
        return
    handler = subcommands.get(args.command)
    if handler is not None:
        handler()
        return
    if args.command in _CONVERT_COMMANDS:
        cmd_convert(
            args.accession,
            args.command.split("-to-")[1],
            args.save_to,
            parquet=args.parquet is not None,
            source=args.parquet or None,
        )
        return

    if args.enriched is None and args.norm is None:
        # A bare `seqout` asks what the tool does; silence answers nothing.
        parser.print_help()
        return
    if args.norm is not None:
        run_norm(args.norm, args.model, port=args.port, base_url=args.base_url)
    if args.enriched is not None:
        cmd_enriched(args.enriched)


def _classify(sq: SeqoutAPIClient, acc: str) -> tuple[str | None, str | None]:
    """Ask the backend (entity, database) for an accession, else use prefixes."""
    try:
        info = sq.classify_accession(acc)
        if info.valid and info.entity:
            return info.entity, info.database
    except Exception:  # noqa: S110
        pass
    up = acc.upper()
    # the prefix table mirrors the backend classifier when classify is unreachable
    for prefixes, entity, database in _ACCESSION_TABLE:
        if up.startswith(prefixes):
            return entity, database
    return None, None


def cmd_show_run(sq: SeqoutAPIClient, acc: str, console: Console) -> None:
    try:
        with console.status(f"[bold]Fetching {acc}…[/]"):
            run = sq.fetch_run(acc)
    except Exception as e:
        console.print(f"[red]Failed to fetch {acc}:[/] {e}")
        raise SystemExit(1) from e

    parent = " · ".join(
        p
        for p in (
            f"study {run.study_accession}" if run.study_accession else "",
            f"experiment {run.experiment_accession}"
            if run.experiment_accession
            else "",
        )
        if p
    )
    table = Table(
        title=run.run_accession,
        title_style="bold",
        header_style="bold green",
    )
    table.add_column("field", style="cyan", no_wrap=True)
    table.add_column("value", overflow="fold")
    for field, value in (
        ("library_layout", run.library_layout),
        ("fastq_ftp", run.fastq_ftp),
        ("fastq_bytes", run.fastq_bytes),
        ("fastq_md5", run.fastq_md5),
        ("sra_ftp", run.sra_ftp),
        ("ncbi_sra_url", run.ncbi_sra_url),
        ("ncbi_sra_lite_url", run.ncbi_sra_lite_url),
    ):
        if value not in (None, "", []):
            table.add_row(field, str(value))
    renderables = [table]
    if parent:
        renderables.insert(
            0,
            Panel(f"[dim]part of[/] {parent}", border_style="cyan", expand=False),
        )
    _page(console, *renderables)


def cmd_show(
    accession: str, *, parquet: bool = False, source: str | None = None
) -> None:
    if parquet:
        _cmd_show_parquet(accession.strip(), source)
        return

    console = Console()
    acc = accession.strip()

    show_samples = False
    title: str | None = None
    description: str | None = None
    organisms: list[str] = []
    keys = "experiments"
    samples: list[ExperimentSample] = []
    experiments: list[StudyExperimentsResult] = []
    try:
        with connect_to_seqout(backend="api") as sq:
            with console.status(f"[bold]Identifying {acc}…[/]"):
                entity, database = _classify(sq, acc)
            # AE/GEA E-* accessions classify as experiments but behave as projects.
            is_project = (
                entity in ("series", "study", "bioproject")
                or database == "arrayexpress"
            )
            if not is_project:
                if entity == "run":
                    cmd_show_run(sq, acc, console)
                    return
                cmd_show_sample(sq, acc, console)
                return
            show_samples = entity == "series" or database == "arrayexpress"
            with console.status(f"[bold]Fetching {acc}…[/]"):
                title, description, organisms = _project_header(sq, acc)
                if show_samples:
                    samples = list(sq.fetch_samples(acc))
                    keys = "samples"
                else:
                    experiments = list(sq.fetch_study_experiments(acc))
                    keys = "experiments"
    except Exception as e:
        console.print(f"[red]Failed to fetch {acc}:[/] {e}")
        raise SystemExit(1) from e

    n = len(samples) if show_samples else len(experiments)
    orgs = ", ".join(organisms) or "[dim]—[/]"
    body = (
        f"[bold]{title or acc}[/]\n[dim]{acc}[/]  •  organisms: {orgs}  •  {n} {keys}"
    )
    if description:
        body += f"\n\n{description.strip()}"
    panel = Panel(body, border_style="cyan", expand=False)

    if not (samples or experiments):
        console.print(panel)
        console.print(f"[yellow]No {keys} found for {acc}.[/]")
        return

    table = Table(show_lines=False, header_style="bold green")
    if show_samples:
        table.add_column("accession", style="bold cyan", no_wrap=True)
        table.add_column("title", overflow="fold")
        table.add_column("type", no_wrap=True)
        table.add_column("organism", overflow="fold")
        for s in samples:
            ch = s.channels[0] if s.channels else None
            org = ch.organism.text if ch and ch.organism else "—"
            table.add_row(s.accession, s.title or "—", s.sample_type or "—", org)
    else:
        table.add_column("accession", style="bold cyan", no_wrap=True)
        table.add_column("title", overflow="fold")
        table.add_column("strategy", no_wrap=True)
        table.add_column("platform", no_wrap=True)
        table.add_column("instrument", overflow="fold")
        table.add_column("#", justify="right")
        for e in experiments:
            table.add_row(
                e.accession,
                e.title or "—",
                e.library_strategy,
                e.platform,
                e.instrument_model,
                str(len(e.samples)),
            )
    tip = (
        f"[dim]Tip: `seqout metadata {acc}` gives every field, and saves it with -o.[/]"
    )
    _page(console, panel, table, tip)


def _cmd_show_parquet(acc: str, source: str | None) -> None:
    """Show a study, sample list, experiment list, or run from parquet."""
    console = Console()
    up = acc.upper()
    client = _open_backend(parquet=True, source=source)

    if up.startswith(RUN_PREFIXES):
        cmd_show_run(client, acc, console)  # parquet.fetch_run returns StudyRunsResult
        return

    is_geo_ae = up.startswith(_GEO_PREFIXES)
    if not (is_geo_ae or up.startswith(_STUDY_PREFIXES)):
        console.print(
            f"[yellow]{acc}: sample-level detail isn't available on the parquet "
            "backend.[/] Show its study/series, or drop --parquet for the API."
        )
        return

    try:
        study = client.fetch_study(acc)
        orgs = ", ".join(study.organisms or []) or "[dim]—[/]"
        console.print(
            Panel(
                f"[bold]{study.title}[/]\n[dim]{study.accession}[/]  •  "
                f"organisms: {orgs}  •  {study.num_experiments} experiments, "
                f"{study.num_samples} samples",
                border_style="cyan",
                expand=False,
            )
        )
    except Exception:
        console.print(Panel(f"[bold]{acc}[/]", border_style="cyan", expand=False))

    try:
        if is_geo_ae:
            samples = client.fetch_samples(acc)
            if not samples:
                console.print(f"[yellow]No samples found for {acc}.[/]")
                return
            table = Table(show_lines=False, header_style="bold green")
            table.add_column("accession", style="bold cyan", no_wrap=True)
            table.add_column("title", overflow="fold")
            table.add_column("organism", overflow="fold")
            for s in samples:
                org = s.channels[0].organism if s.channels else None
                table.add_row(s.accession, s.title or "—", org or "—")
        else:
            experiments = client.fetch_experiments(acc)
            if not experiments:
                console.print(f"[yellow]No experiments found for {acc}.[/]")
                return
            table = Table(show_lines=False, header_style="bold green")
            table.add_column("accession", style="bold cyan", no_wrap=True)
            table.add_column("title", overflow="fold")
            table.add_column("strategy", no_wrap=True)
            table.add_column("platform", no_wrap=True)
            table.add_column("instrument", overflow="fold")
            for e in experiments:
                table.add_row(
                    e.accession,
                    e.title or "—",
                    e.library_strategy,
                    e.platform,
                    e.instrument_model,
                )
    except Exception as e:
        console.print(
            f"[yellow]No per-sample/experiment detail for {acc} on parquet[/] "
            f"[dim]({e})[/]"
        )
        return
    _page(console, table)


def cmd_show_sample(sq: SeqoutAPIClient, acc: str, console: Console) -> None:
    try:
        with console.status(f"[bold]Fetching {acc}…[/]"):
            if acc.upper().startswith("GSM"):
                detail = sq.fetch_geo_sample_detailed_metadata(acc)
            else:
                detail = sq.fetch_sample_detailed_metadata(acc)
    except Exception as e:
        console.print(f"[red]Failed to fetch {acc}:[/] {e}")
        raise SystemExit(1) from e

    s = detail.sample
    proj = detail.project
    panel = Panel(
        f"[dim]part of[/] [bold]{proj.accession}[/]: {proj.title}",
        border_style="cyan",
        expand=False,
    )

    table = Table(
        title=acc, title_style="bold", header_style="bold green", show_lines=False
    )
    table.add_column("field", style="cyan", no_wrap=True)
    table.add_column("value", overflow="fold")

    def row(field: str, value: object) -> None:
        if value not in (None, "", []):
            table.add_row(field, str(value))

    if isinstance(s, ExperimentSample):
        ch = s.channels[0] if s.channels else None
        org = ch.organism.text if ch and ch.organism else None
        row("title", s.title)
        row("description", s.description)
        row("sample_type", s.sample_type)
        row("organism", org)
        row("platform", s.platform_ref)
        row("published", s.published_at)
        attrs = s.channels[0].characteristics if s.channels else {}
    else:
        row("title", s.title)
        row("alias", s.alias)
        row("description", s.description)
        row("scientific_name", s.scientific_name)
        row("taxon_id", s.taxon_id)
        row("submission", s.submission)
        attrs = s.attributes or {}

    if attrs:
        table.add_section()
        for k, v in attrs.items():
            row(k, v)

    _page(console, panel, table)


def _results_table(title: str, rows: list) -> Table:
    table = Table(title=title, title_style="bold", header_style="bold green")
    table.add_column("accession", style="bold cyan", no_wrap=True)
    table.add_column("src", no_wrap=True)
    table.add_column("title", overflow="fold")
    table.add_column("organisms", overflow="fold")
    table.add_column("cited", justify="right")
    for r in rows:
        table.add_row(
            r.accession,
            r.source or _source_from_prefix(r.accession) or "—",
            r.title,
            ", ".join(r.organisms) or "—",
            str(r.citation_count) if r.citation_count else "—",
        )
    return table


def _source_from_prefix(acc: str) -> str | None:
    """Best-effort source label from an accession prefix (author rows omit it)."""
    up = acc.upper()
    if up.startswith("E-GEAD"):
        return "gea"
    for prefixes, _entity, database in _ACCESSION_TABLE:
        if up.startswith(prefixes):
            return database
    return None


_SAVE_COLS = [
    "accession",
    "source",
    "title",
    "organisms",
    "countries",
    "citation_count",
    "journal",
    "doi",
    "pmid",
    "updated_at",
]


def _save_results(results: list, path: Path) -> None:
    """Write results to path in the format its extension names."""
    if path.suffix.lower() == ".json":
        rows = [r.model_dump(mode="json") for r in results]
    else:
        rows = [{c: getattr(r, c) for c in _SAVE_COLS} for r in results]
    save_rows(rows, path)


def _page(console: Console, *renderables: object) -> None:
    """Use the system pager on TTYs. LESS flags preserve colour and wide tables."""
    if not sys.stdout.isatty():
        for r in renderables:
            console.print(r)
        return
    os.environ.setdefault("LESS", "-R -S -F -X")
    with console.pager(styles=True):
        for r in renderables:
            console.print(r)


def _project_header(
    sq: SeqoutAPIClient,
    acc: str,
) -> tuple[str | None, str | None, list[str]]:
    """Project title, description, and organisms, with summary fallback."""
    try:
        m = sq.fetch_project_metadata(acc)
    except Exception:  # noqa: S110
        pass
    else:
        return m.title, (m.summary or None), (m.organisms or [])
    try:
        s = sq.fetch_project_summary(acc)
    except Exception:
        return None, None, []
    else:
        return s.title, (s.description or None), (s.organisms or [])


def _read_key() -> str:
    """Read one keypress and return arrow names when decoded."""
    if os.name == "nt":
        import msvcrt  # noqa: PLC0415

        ch = msvcrt.getwch()
        # an arrow arrives as a prefix and a second character
        if ch in ("\x00", "\xe0"):
            return {"M": "right", "K": "left"}.get(msvcrt.getwch(), "")
        return ch
    # lazy POSIX imports keep the module importable on Windows
    import select  # noqa: PLC0415
    import termios  # noqa: PLC0415
    import tty  # noqa: PLC0415

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        # os.read avoids stdin buffering that hides arrow-key tails
        ch = os.read(fd, 1).decode(errors="ignore")
        if ch == "\x1b" and select.select([fd], [], [], 0.05)[0]:
            ch += os.read(fd, 2).decode(errors="ignore")
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return {"\x1b[C": "right", "\x1b[D": "left"}.get(ch, ch)


def _paged(
    console: Console,
    it: Iterator[Any],
    page_size: int,
    *,
    label: str,
    make_table: Callable[[str, list], Table],
    hint: str,
    noun: str = "result",
    total: int | None = None,
) -> None:
    """Page through rows lazily with arrow keys."""
    buffer: list = []
    exhausted = False

    def ensure(n: int) -> None:
        nonlocal exhausted
        while not exhausted and len(buffer) < n:
            try:
                buffer.append(next(it))
            except StopIteration:
                exhausted = True

    with console.status("[bold]Working…[/]"):
        ensure(page_size)

    if not buffer:
        console.print(f"[yellow]Nothing for[/] {label}.")
        return

    page = 0
    while True:
        ensure((page + 1) * page_size)
        rows = buffer[page * page_size : (page + 1) * page_size]
        pages = f"/{-(-len(buffer) // page_size)}" if exhausted else "+"
        # known totals show the remaining pages before paging starts
        seen = total if total is not None else len(buffer)
        found = (
            f" · {seen} {noun}{'s' if seen != 1 else ''}"
            if total is not None or exhausted
            else f" · {len(buffer)}+ so far"
        )
        console.clear()
        console.print(make_table(f"{label} — page {page + 1}{pages}{found}", rows))
        console.print(hint)
        key = _read_key()
        if key in ("q", "\x1b", "\x03"):
            break
        if key == "right":
            ensure((page + 2) * page_size)
            if len(buffer) > (page + 1) * page_size:
                page += 1
        elif key == "left":
            page = max(0, page - 1)


def _paged_search(
    console: Console,
    query: str,
    it: Iterator[SearchResult],
    page_size: int,
    total: int | None = None,
) -> None:
    _paged(
        console,
        it,
        page_size,
        label=repr(query),
        make_table=_results_table,
        hint="[dim]← prev · → next · q quit — `seqout show <accession>` to inspect[/]",
        total=total,
    )


def _merge_augmented(
    extra: list[SearchResult],
    results: Iterator[SearchResult],
) -> Iterator[SearchResult]:
    """Yield corrected extras first, then unseen literal results."""
    seen = {(r.source, r.accession) for r in extra}
    yield from extra
    for r in results:
        if (r.source, r.accession) not in seen:
            yield r


def _print_correction(console: Console, correction: SearchCorrection | None) -> None:
    """Surface the backend's spelling correction, as the web banner does."""
    if correction is None:
        return
    orig, fixed = correction.original_query, correction.corrected_query
    if correction.mode == "replaced":
        console.print(
            f"[yellow]Showing results for[/] {fixed!r} "
            f"[dim](corrected from {orig!r})[/]"
        )
    elif correction.extra_results:
        console.print(
            f"[yellow]Did you mean[/] {fixed!r}? "
            f"[dim]added {len(correction.extra_results)} match(es) below[/]"
        )


def cmd_enriched(accession: str) -> None:
    """Run the older seqout --enriched ACC, which is seqout enrichment ACC."""
    show_table("enrichment", accession, max_rows=sys.maxsize)


def cmd_similar(accession: str, limit: int, save_to: Path | None) -> None:
    """List precomputed nearest-neighbour studies in embedding space."""
    console = Console()
    err = Console(stderr=True)
    try:
        with connect_to_seqout(backend="api") as sq:
            hits = sq.fetch_similar(accession, limit=limit)
    except Exception as e:
        err.print(f"[red]Failed:[/] {e}")
        raise SystemExit(1) from e
    if not hits:
        err.print(f"[yellow]No precomputed similar studies for {accession}.[/]")
        return
    rows = hits.model_dump(mode="json")
    if save_to is not None or not sys.stdout.isatty():
        save_rows(rows, save_to)
        if save_to is not None:
            console.print(
                f"[green]Saved {len(rows)} similar study(ies) to[/] {save_to}"
            )
        return
    table = Table(
        title=f"Studies similar to {accession.strip().upper()} ({len(rows)})",
        header_style="bold green",
    )
    table.add_column("accession", style="bold cyan", no_wrap=True)
    table.add_column("distance", justify="right", no_wrap=True)
    table.add_column("source", no_wrap=True)
    table.add_column("organisms", overflow="fold")
    table.add_column("title", overflow="fold")
    for h in hits:
        dist = f"{h.distance:.4f}" if h.distance is not None else "—"
        table.add_row(
            h.accession,
            dist,
            h.source or "—",
            ", ".join(h.organisms) or "—",
            h.title or "—",
        )
    console.print(table)


def cmd_search(
    query: str | None,
    db: Literal["geo", "sra", "arrayexpress", "ena", "gsa", "dra", "gea"] | None,
    limit: int,
    sortby: Literal["citations", "journal", "year"] | None,
    max_results: int | None = None,
    date_range: DateRange | None = None,
    organism: str | None = None,
    library_strategy: list[str] | None = None,
    platform: list[str] | None = None,
    library_source: list[str] | None = None,
    save_to: Path | None = None,
    country: list[str] | None = None,
    journal: list[str] | None = None,
    instrument_model: list[str] | None = None,
    assay_l1: str | None = None,
    assay_l2: str | None = None,
    exclude_ontology: list[str] | None = None,
    *,
    multi_platform: bool = False,
    long_read: bool = False,
    single_cell: bool = False,
    microbes: Literal["found", "none"] | None = None,
    natural_language: bool = False,
    structured: bool = False,
    case_sensitive: bool = False,
) -> None:
    console = Console()
    if natural_language and (single_cell or microbes):
        console.print("[red]--single-cell and --microbes do not combine with --nl.[/]")
        raise SystemExit(1)
    if natural_language:
        if not query:
            console.print("[red]--nl requires a plain-English query sentence.[/]")
            raise SystemExit(1)
        try:
            with connect_to_seqout(backend="api") as sq:
                nl_limit = min(max_results or limit, 200)
                found = sq.search_nl(query, limit=nl_limit, source=db)
        except Exception as e:
            console.print(f"[red]Search failed:[/] {e}")
            raise SystemExit(1) from e
        results = list(found)
        if not results:
            console.print(f"[yellow]No results for[/] {query}.")
            return
        if save_to is not None:
            _save_results(results, save_to)
            console.print(f"[green]Saved {len(results)} result(s) to[/] {save_to}")
            return
        console.print(_results_table(f"{query} — {len(results)} result(s)", results))
        return
    date_from, date_to = date_range or (None, None)
    filters = {
        "db": db,
        "organism": organism,
        "library_strategy": library_strategy,
        "library_source": library_source,
        "platform": platform,
        "country": country,
        "journal": journal,
        "instrument_model": instrument_model,
        "multi_platform": multi_platform or None,
        "long_read": long_read or None,
        "assay_l1": assay_l1,
        "assay_l2": assay_l2,
        "date_from": date_from.isoformat() if date_from else None,
        "date_to": date_to.isoformat() if date_to else None,
        "exclude_ontology": exclude_ontology,
        "case_sensitive": case_sensitive or None,
    }
    # match switches: they do not satisfy the query requirement
    switches = {"exclude_ontology", "case_sensitive"}
    if not query and not any(v for k, v in filters.items() if k not in switches):
        console.print(
            "[red]Provide a search query or at least one filter[/] "
            "(-O/-S/-P/-C/-d/--db/--country/--journal/--assay).",
        )
        raise SystemExit(1)
    label = query or "(filter-only)"  # query is optional in query-less search
    try:
        # plan_search chooses the endpoint and the local work
        plan = plan_search(
            query, sortby=sortby, structured=structured or None, **filters
        )
        params = plan.params
    except Exception as e:
        console.print(f"[red]Invalid query:[/] {e}")
        raise SystemExit(1) from e

    try:
        with connect_to_seqout(backend="api") as sq:
            # page 0 carries spelling correction
            correction, total, it = sq._search_with_correction(params)  # noqa: SLF001
            if plan.has_local_work:
                # local work preserves filters the endpoint cannot apply
                it = iter(apply_plan(it, plan))
            if microbes:
                Console(stderr=True).print(
                    "[dim]Looking up the microbe screen of each result "
                    f"(the first {MICROBE_SCAN} at most)…[/]"
                )
            kept = keep_studies(sq, it, single_cell=single_cell, microbes=microbes)
            it = _warnings_to_stderr(kept)
            if single_cell or microbes:
                # the server counted the rows before these filters
                total = None
            _print_correction(console, correction)
            augmented = correction and correction.mode == "augmented"
            if augmented and correction.extra_results:
                # augmented corrected matches display first, as in the web app
                it = _merge_augmented(correction.extra_results, it)
            if save_to is None and sys.stdin.isatty() and sys.stdout.isatty():
                if max_results is not None:
                    it = itertools.islice(it, max_results)
                _paged_search(console, label, it, limit, total)
                return
            with console.status("[bold]Searching…[/]"):
                # -p controls interactive pages. Exports read to max_results.
                results = (
                    list(itertools.islice(it, max_results))
                    if max_results is not None
                    else list(it)
                    if save_to is not None
                    else list(itertools.islice(it, limit))
                )
    except Exception as e:
        console.print(f"[red]Search failed:[/] {e}")
        raise SystemExit(1) from e

    if not results:
        console.print(f"[yellow]No results for[/] {label}.")
        return
    if save_to is not None:
        _save_results(results, save_to)
        of_total = f" of {total}" if total is not None and total > len(results) else ""
        console.print(
            f"[green]Saved {len(results)}{of_total} result(s) to[/] {save_to}"
        )
        return
    shown = (
        f"{len(results)} of {total}"
        if total is not None and total > len(results)
        else str(len(results))
    )
    console.print(_results_table(f"{label} — {shown} result(s)", results))
    console.print("[dim]Tip: `seqout show <accession>` to inspect a result.[/]")


def _warnings_to_stderr(rows: Iterable[SearchResult]) -> Iterator[SearchResult]:
    """Print the warnings of a lazy library filter as CLI notes."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        yield from rows
    for w in caught:
        Console(stderr=True).print(f"[yellow]{w.message}[/]")


@contextlib.contextmanager
def _quiet_logger(name: str) -> Iterator[None]:
    """Mute a logger for a block to suppress duplicate messages."""
    log = logging.getLogger(name)
    before = log.disabled
    log.disabled = True
    try:
        yield
    finally:
        log.disabled = before


def _bams_table(
    title: str, rows: list, exp_titles: dict[str, str] | None = None
) -> Table:
    """BAM listing columns in website order."""
    table = Table(title=title, title_style="bold", header_style="bold green")
    # flexible columns absorb long filenames and clipped titles
    table.add_column("run", no_wrap=True)
    table.add_column("experiment", no_wrap=True)
    table.add_column("title", overflow="ellipsis", max_width=28)
    table.add_column("file", style="bold cyan", overflow="fold", ratio=2)
    table.add_column("type", no_wrap=True)
    table.add_column("size", justify="right", no_wrap=True)
    table.add_column("readable", no_wrap=True)
    for b in rows:
        exp = b.experiment_accession or ""
        table.add_row(
            b.run_accession or "—",
            exp or "—",
            (exp_titles or {}).get(exp) or "—",
            b.filename or "—",
            b.semantic_name or "—",
            _pretty_bytes(b.size or 0),
            "[green]yes[/]" if b.open_url else "[yellow]requester-pays[/]",
        )
    return table


def _onto_table(term: Any, max_rows: int) -> Table:
    """One term's synonyms and children, each with the identifiers it carries."""
    children = term.children or []
    table = Table(
        title=f"{term.name} — {term.synonym_total} synonym(s), "
        + (
            f"{len(children)}{'+' if term.children_truncated else ''} child(ren)"
            if term.children is not None
            else "children not fetched"
        ),
        title_style="bold",
        header_style="bold green",
    )
    table.add_column("relation", no_wrap=True)
    table.add_column("term", style="bold cyan", overflow="fold")
    table.add_column("identifiers", overflow="fold", ratio=2)
    table.add_row("[bold]term[/]", term.name, ", ".join(term.xrefs) or "—")
    for kind, rows in (("synonym", term.synonyms), ("child", children)):
        for row in rows[:max_rows]:
            table.add_row(
                f"[dim]{kind}[/]",
                row.name + (" [dim]▸[/]" if row.has_children else ""),
                ", ".join(row.xrefs) or "[dim]—[/]",
            )
        if len(rows) > max_rows:
            table.add_row(
                f"[dim]{kind}[/]", f"[dim]… {len(rows) - max_rows} more[/]", ""
            )
    return table


def cmd_onto(terms: list[str], max_hops: int, max_rows: int, *, children: bool) -> None:
    """Look terms up in the ontology graph that the search expands queries with."""
    console = Console()
    found = 0
    try:
        with connect_to_seqout(backend="api") as sq:
            with console.status("[bold]Reading the ontology graph…[/]"):
                looked_up = [
                    (t, sq.ontology(t, max_hops, children=children)) for t in terms
                ]
            renderables: list[object] = []
            for asked, term in looked_up:
                if term is None:
                    console.print(f"[yellow]{asked!r} is not in the ontology graph.[/]")
                    continue
                found += 1
                renderables.append(_onto_table(term, max_rows))
            if renderables:
                _page(console, *renderables)
                console.print(
                    "[dim]▸ marks a term that expands further · "
                    "identifiers are source CURIEs[/]"
                )
    except Exception as e:
        console.print(f"[red]Failed:[/] {e}")
        raise SystemExit(1) from e
    if not found:
        raise SystemExit(1)


def _experiment_titles(sq: Any, accession: str) -> dict[str, str]:
    """
    Map each experiment accession to its title, for the BAM listing's title column.

    Missing titles leave the listing available.
    """
    try:
        experiments = sq.fetch_study_experiments(accession)
    except Exception:
        return {}
    rows = getattr(experiments, "root", experiments)
    return {e.accession: e.title for e in rows if e.accession and e.title}


def _by_size(bams: Any) -> list:
    """Order files largest first so totals match the visible rows."""
    return sorted(bams.root, key=lambda b: b.size or 0, reverse=True)


def _pretty_bytes(n: int | None) -> str:
    if not n or n <= 0:
        return "—"
    units = ["B", "kB", "MB", "GB", "TB", "PB"]
    i = min(len(units) - 1, int(math.log(n, 1000)))
    return f"{n / 1000**i:.1f} {units[i]}"


def _save_bams(bams: Any, exp_titles: dict[str, str], path: Path) -> None:
    """Write every row with URLs, including requester-pays entries."""
    rows = [
        {
            "run_accession": b.run_accession or "",
            "experiment_accession": b.experiment_accession or "",
            "experiment_title": exp_titles.get(b.experiment_accession or "", ""),
            "filename": b.filename or "",
            "semantic_name": b.semantic_name or "",
            "size": b.size or "",
            "md5": b.md5 or "",
            "url": b.url or "",
            "https_url": b.https_url or "",
            "s3_url": b.s3_url or "",
            "requester_pays": not b.open_url,
        }
        for b in _by_size(bams)
    ]
    save_rows(rows, path)


def cmd_bams(
    accession: str,
    out: Path | None,
    max_rows: int = 20,
    save_to: Path | None = None,
) -> None:
    console = Console()
    acc = accession.strip()
    try:
        with connect_to_seqout(backend="api") as sq:
            with console.status(f"[bold]Reading {acc}…[/]"):
                bams = sq.get(acc).bams
            if not bams.root:
                console.print(f"[yellow]{acc} has no submitted alignment files.[/]")
                return

            size = _pretty_bytes(bams.total_bam_bytes)
            titles = _experiment_titles(sq, sq.get(acc).sra or acc)
            table_of = functools.partial(_bams_table, exp_titles=titles)

            if save_to is not None:
                _save_bams(bams, titles, save_to)
                paid = len(bams.requester_pays)
                console.print(
                    f"[green]Wrote {bams.total_bams} row(s) to[/] {save_to}"
                    + (f" [dim]({paid} requester-pays)[/]" if paid else "")
                )
                if out is None:
                    return

            if out is None and sys.stdin.isatty() and sys.stdout.isatty():
                _paged(
                    console,
                    iter(_by_size(bams)),
                    max_rows,
                    label=f"{acc} ({size})",
                    make_table=table_of,
                    hint="[dim]← prev · → next · q quit — -o DIR to download[/]",
                    noun="file",
                    total=bams.total_bams,
                )
                return

            console.print(
                table_of(
                    f"{acc} — {bams.total_bams} alignment file(s), {size}",
                    _by_size(bams)[:max_rows],
                )
            )
            if len(bams.root) > max_rows:
                console.print(
                    f"[dim]Showing {max_rows} of {bams.total_bams}; -m N for more.[/]"
                )

            paid = bams.requester_pays
            if paid:
                example = next((b.s3_url for b in paid if b.s3_url), None)
                console.print(
                    f"[yellow]{len(paid)} of {bams.total_bams} file(s) are in "
                    "requester-pays storage and cannot be fetched anonymously.[/]"
                )
                if example:
                    console.print(
                        "[dim]Reading them bills your own account:[/] "
                        f"aws s3 cp --request-payer requester {example} ."
                    )
            open_files = bams.openly_readable
            if out is None:
                if open_files:
                    console.print(
                        f"[dim]-o DIR to download the "
                        f"{len(open_files)} openly readable file(s).[/]"
                    )
                return
            if not open_files:
                console.print("[yellow]Nothing here can be fetched anonymously.[/]")
                return

            # The paid ones were reported above, so the library must not say it again.
            with _quiet_logger("seqout.clients.api"):
                paths = sq.download_bams(acc, out)
            console.print(f"[green]Downloaded {len(paths)} file(s) to[/] {out}")
    except Exception as e:
        console.print(f"[red]Failed:[/] {e}")
        raise SystemExit(1) from e


SAMPLE_PREFIXES = (*_SAMPLE_PREFIXES, *_EXP_PREFIXES, *_RUN_PREFIXES)


def _resolve_accession(sq: SeqoutAPIClient, acc: str, want: str) -> str | None:
    """
    Resolve an accession to the project kind a downloader needs.

    want="runs" returns an SRA/ENA/GSA/BioProject study. want="geo" returns a
    GEO/ArrayExpress series. Returns None when no linked project exists.
    """
    targets = _STUDY_PREFIXES if want == "runs" else _GEO_PREFIXES
    if acc.upper().startswith(targets):
        return acc
    # client-owned cross-source lookup keeps this backend-agnostic
    return sq.linked_study(acc) if want == "runs" else sq.linked_geo(acc)


def cmd_download(
    accession: str, out: str | None, *, parquet: bool = False, source: str | None = None
) -> None:
    console = Console()
    acc = accession.strip()
    up = acc.upper()

    if parquet and up.startswith(SAMPLE_PREFIXES):
        console.print(
            f"[yellow]Sample metadata JSON for {acc} isn't available on the "
            "parquet backend.[/] Use a project accession, or drop --parquet."
        )
        raise SystemExit(1)

    table: list[dict[str, Any]] = []
    try:
        with (
            _open_backend(parquet=parquet, source=source) as sq,
            console.status(f"[bold]Fetching {acc}…[/]"),
        ):
            if up.startswith(SAMPLE_PREFIXES):
                if up.startswith("GSM"):
                    detail = sq.fetch_geo_sample_detailed_metadata(acc)
                else:
                    detail = sq.fetch_sample_detailed_metadata(acc)
                data = detail.model_dump()
            else:
                is_geo = up.startswith(_GEO_PREFIXES)

                def header() -> dict[str, Any] | None:
                    try:
                        return sq.fetch_project_metadata(acc).model_dump()
                    except Exception:
                        return None  # Best effort. Samples are the payload.

                fetch = sq.fetch_samples if is_geo else sq.fetch_study_experiments
                if parquet:
                    # two threads cannot share one DuckDB connection
                    project, rows = header(), fetch(acc)
                else:
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        pending = pool.submit(header)
                        rows = fetch(acc)
                        project = pending.result()
                data = {"accession": acc, "project": project, "samples": rows.to_dict()}
                table = flatten_records(dump_records(rows))
    except Exception as e:
        console.print(f"[red]Failed to fetch {acc}:[/] {e}")
        raise SystemExit(1) from e

    dest = Path(out) if out else Path(f"{acc}.json")
    if dest.is_dir():
        dest = dest / f"{acc}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(data, indent=2, default=str, ensure_ascii=False))
    console.print(
        f"[green]✓[/] wrote [bold]{dest}[/]  [dim]({dest.stat().st_size:,} bytes)[/]"
    )
    if table:
        # the same samples as a table
        flat = dest.with_suffix(".csv")
        save_rows(table, flat)
        console.print(f"[green]✓[/] wrote [bold]{flat}[/]")


def cmd_download_supplementary(
    accession: str,
    out: str | None,
    *,
    parquet: bool = False,
    source: str | None = None,
    progress: bool = True,
) -> None:
    console = Console(quiet=not progress)
    err = Console(stderr=True)
    acc = accession.strip()
    out_dir = Path(out) if out else Path(acc)
    try:
        with _open_backend(parquet=parquet, source=source) as sq:
            with console.status(f"[bold]Looking up {acc}…[/]"):
                geo = _resolve_accession(sq, acc, "geo") or acc
                if geo != acc:
                    console.print(f"[dim]{acc} → {geo} (linked GEO series)[/]")
                meta = sq.fetch_project_metadata(geo)
            n = len(meta.supplementary_data)
            if not n:
                console.print(f"[yellow]No supplementary files listed for {geo}.[/]")
                return
            console.print(
                f"Downloading [bold]{n}[/] supplementary file(s) → [bold]{out_dir}/[/]"
            )
            sq.download_project_supplementary_data(meta, out_dir, with_pbar=progress)
    except RuntimeError as e:
        err.print(f"[red]{e}[/]")
        raise SystemExit(1) from e
    except Exception as e:
        err.print(f"[red]Failed:[/] {e}")
        raise SystemExit(1) from e
    console.print(f"[green]✓[/] done → [bold]{out_dir}/[/]")


RUN_PREFIXES = _RUN_PREFIXES


def _resolve_run_study(sq: SeqoutAPIClient, run_acc: str) -> str | None:
    return sq.resolve_study(run_acc)


def _select_run_files(
    console: Console, run: StudyRunsResult, mode: StudyRunDownloadMode | None
) -> list[RunFile] | None:
    """Return the run's files the user picks, or None when there are none."""
    files = run.files(mode)
    if not files:
        console.print(
            f"[red]{run.run_accession} is not served as"
            f" {mode or 'any downloadable copy'}.[/]"
        )
        return None

    if run.library_layout == "PAIRED" and len(files) == 1:
        console.print(
            "[yellow]⚠ Interleaved PE:[/] paired-end reads are in a single interleaved "
            "file. Use [bold]fasterq-dump --split-3[/] to extract R1/R2."
        )

    if len(files) > 1 and sys.stdin.isatty():
        choices = [
            questionary.Choice(
                title=f"{f.name}  ({_pretty_bytes(f.bytes)})", value=i, checked=False
            )
            for i, f in enumerate(files)
        ]
        picks = questionary.checkbox(
            f"{run.run_accession}: select {files[0].mode} files "
            "(space to toggle, enter to confirm)",
            choices=choices,
            **_QPROMPT,
        ).ask()
        if picks is None:  # cancelled (ctrl-c / esc)
            console.print("[yellow]Cancelled.[/]")
            return None
        if not picks:
            console.print("[yellow]Nothing selected.[/]")
            return None
        files = [files[i] for i in picks]

    console.print(f"Selected [bold]{len(files)}[/] file(s).")
    return files


def cmd_download_runs(
    accession: str,
    out: str | None,
    mode: StudyRunDownloadMode | None,
    *,
    parquet: bool = False,
    source: str | None = None,
    progress: bool = True,
) -> None:
    console = Console(quiet=not progress)
    err = Console(stderr=True)
    acc = accession.strip()
    up = acc.upper()
    out_dir = Path(out) if out else Path(acc)
    try:
        with _open_backend(parquet=parquet, source=source) as sq:
            if up.startswith(RUN_PREFIXES):
                with console.status(f"[bold]Resolving {acc}…[/]"):
                    study = _resolve_run_study(sq, acc)
                    if study is None:
                        err.print(f"[yellow]Couldn't find the study for run {acc}.[/]")
                        raise SystemExit(1)
                    runs = sq.fetch_study_runs(study, full=True)
                run = next((r for r in runs if r.run_accession.upper() == up), None)
                if run is None:
                    err.print(f"[yellow]Run {acc} not found in {study}.[/]")
                    raise SystemExit(1)
                console.print(f"[dim]{acc} → {study}[/]")
                files = _select_run_files(console, run, mode)
                if files is None:
                    return
                console.print(
                    f"Downloading [bold]{len(files)}[/] file(s) of {run.run_accession}"
                    f" → [bold]{out_dir}/[/]"
                )
                sq.download_files(
                    [f.url for f in files],
                    out_dir,
                    names=[f.name for f in files],
                    md5s=[f.md5 for f in files],
                    with_pbar=progress,
                )
            else:
                with console.status(f"[bold]Fetching runs for {acc}…[/]"):
                    study = _resolve_accession(sq, acc, "runs")
                    if study is None:
                        err.print(
                            "[yellow]No SRA/ENA study linked to"
                            f" {acc}; can't fetch runs.[/]"
                        )
                        raise SystemExit(1)
                    if study != acc:
                        console.print(f"[dim]{acc} → {study} (linked SRA study)[/]")
                    runs = sq.fetch_study_runs(study, full=True)
                if not runs:
                    console.print(f"[yellow]No runs found for {study}.[/]")
                    return
                console.print(
                    f"Downloading [bold]{len(runs)}[/] run(s) as"
                    f" [bold]{mode or 'first available copy'}[/]"
                    f" → [bold]{out_dir}/[/]"
                )
                sq.download_study_runs_data(
                    runs, out_dir, mode=mode, with_pbar=progress
                )
    except ValueError as e:
        err.print(f"[red]{e}[/]")
        raise SystemExit(1) from e
    except RuntimeError as e:
        err.print(f"[red]{e}[/]")
        raise SystemExit(1) from e
    except Exception as e:
        err.print(f"[red]Failed:[/] {e}")
        raise SystemExit(1) from e
    console.print(f"[green]✓[/] done → [bold]{out_dir}/[/]")


# The row in focus has a pointer, bold text and the accent colour, so colour is
# never the only signal. ANSI names follow the theme of the terminal.
_QPROMPT: dict[str, Any] = {
    "pointer": "❯",  # noqa: RUF001
    "style": questionary.Style(
        [
            ("pointer", "fg:ansicyan bold"),
            ("highlighted", "fg:ansicyan bold noreverse"),
            ("selected", "noreverse"),
            ("answer", "bold"),
        ]
    ),
}


def _sample_supplementary_urls(sq: SeqoutAPIClient, acc: str) -> list[str]:
    """Per-sample supplementary URLs for a GSM, GSE, or ArrayExpress accession."""
    up = acc.upper()
    try:
        if up.startswith("GSM"):
            detail = sq.fetch_geo_sample_detailed_metadata(acc)
            return list(detail.sample.supplementary_data or [])
        if up.startswith(_GEO_PREFIXES):
            return [
                u for s in sq.fetch_samples(acc) for u in (s.supplementary_data or [])
            ]
    except Exception:  # best-effort inventory: absence hides the option
        return []
    return []


def cmd_download_sample_supplementary(
    accession: str,
    out: str | None,
    *,
    parquet: bool = False,
    source: str | None = None,
    progress: bool = True,
) -> None:
    console = Console(quiet=not progress)
    err = Console(stderr=True)
    acc = accession.strip()
    out_dir = Path(out) if out else Path(acc)
    try:
        with _open_backend(parquet=parquet, source=source) as sq:
            with console.status(f"[bold]Looking up samples for {acc}…[/]"):
                urls = _sample_supplementary_urls(sq, acc)
            if not urls:
                console.print(
                    f"[yellow]No per-sample supplementary files for {acc}.[/]"
                )
                return
            console.print(
                f"Downloading [bold]{len(urls)}[/] sample file(s) → [bold]{out_dir}/[/]"
            )
            sq.download_files(urls, out_dir, with_pbar=progress)
    except RuntimeError as e:
        err.print(f"[red]{e}[/]")
        raise SystemExit(1) from e
    except Exception as e:
        err.print(f"[red]Failed:[/] {e}")
        raise SystemExit(1) from e
    console.print(f"[green]✓[/] done → [bold]{out_dir}/[/]")


def _runs_label(label: str, runs: StudyRunsResults) -> str:
    """Append fastq/sra-lite totals to a run-group menu label."""
    totals = {m: runs.total_bytes(m) for m in ("fastq", "sra_lite")}
    sizes = " · ".join(f"{m} {_pretty_bytes(n)}" for m, n in totals.items() if n)
    return f"{label}  ({sizes})" if sizes else label


def _single_run(sq: SeqoutAPIClient, acc: str, up: str) -> StudyRunsResults | None:
    """Resolve a pasted run accession to its study and return only that run."""
    try:
        study = _resolve_run_study(sq, acc)
        if not study:
            return None
        run = next(
            (
                r
                for r in sq.fetch_study_runs(study, full=True)
                if r.run_accession.upper() == up
            ),
            None,
        )
    except Exception:
        return None
    return StudyRunsResults([run]) if run is not None else None


def _download_run_group(
    console: Console, sq: SeqoutAPIClient, runs: StudyRunsResults, out_dir: Path
) -> None:
    """Interactive run download: pick a format, confirm the size, then fetch."""
    modes = [m for m, n in runs.formats().items() if n]
    if not modes:
        console.print("[yellow]No downloadable run files found.[/]")
        return
    mode = questionary.select(
        "Format?",
        choices=modes,
        default="fastq" if "fastq" in modes else modes[0],
        **_QPROMPT,
    ).ask()
    if mode is None:
        return
    total = runs.total_bytes(mode)
    size = f" ({_pretty_bytes(total)})" if total else ""
    if not questionary.confirm(
        f"Download {len(runs)} run(s) as {mode}{size} into {out_dir}/?",
        default=False,
        style=_QPROMPT["style"],
    ).ask():
        console.print("[yellow]Cancelled.[/]")
        return
    console.print(f"Downloading [bold]{len(runs)}[/] run(s) as [bold]{mode}[/]…")
    sq.download_study_runs_data(runs, out_dir, mode=mode)
    console.print(f"[green]✓[/] done → [bold]{out_dir}/[/]")


def cmd_download_interactive(
    accession: str, out: str | None, *, parquet: bool = False, source: str | None = None
) -> None:
    """TTY picker for download <acc> when no mode flag is set."""
    console = Console()
    acc = accession.strip()
    up = acc.upper()
    out_dir = Path(out) if out else Path(acc)
    groups: list[dict] = []

    try:
        with _open_backend(parquet=parquet, source=source) as sq:
            with console.status(f"[bold]Inspecting {acc}…[/]"):
                if up.startswith(RUN_PREFIXES):
                    runs = _single_run(sq, acc, up)
                    if runs:
                        groups.append(
                            {
                                "kind": "runs",
                                "label": _runs_label(f"Run {acc}", runs),
                                "runs": runs,
                            }
                        )
                else:
                    groups.append(
                        {"kind": "metadata", "label": "Metadata (JSON and CSV)"}
                    )
                    geo = _resolve_accession(sq, acc, "geo")
                    if geo:
                        try:
                            meta = sq.fetch_project_metadata(geo)
                        except Exception:
                            meta = None
                        if meta and meta.supplementary_data:
                            groups.append(
                                {
                                    "kind": "project_supp",
                                    "label": "Project supplementary"
                                    f" — {len(meta.supplementary_data)} file(s)",
                                }
                            )
                    supp = _sample_supplementary_urls(sq, acc)
                    if supp:
                        groups.append(
                            {
                                "kind": "sample_supp",
                                "label": f"Sample supplementary — {len(supp)} file(s)",
                                "urls": supp,
                            }
                        )
                    if not up.startswith(SAMPLE_PREFIXES):
                        study = _resolve_accession(sq, acc, "runs")
                        runs = None
                        if study:
                            try:
                                runs = sq.fetch_study_runs(study, full=True)
                            except Exception:
                                runs = None
                        if runs:
                            label = f"Run data — {len(runs)} run(s)"
                            groups.append(
                                {
                                    "kind": "runs",
                                    "label": _runs_label(label, runs),
                                    "runs": runs,
                                }
                            )

            if not groups:
                console.print(f"[yellow]Nothing downloadable found for {acc}.[/]")
                return
            if len(groups) == 1 and groups[0]["kind"] == "metadata":
                console.print(f"[dim]Only metadata is available for {acc}.[/]")
            picks = questionary.select(
                f"{acc}: what do you want to download?",
                choices=_download_choices(groups),
                **_QPROMPT,
            ).ask()
    except RuntimeError as e:
        console.print(f"[red]{e}[/]")
        raise SystemExit(1) from e
    except Exception as e:
        console.print(f"[red]Failed:[/] {e}")
        raise SystemExit(1) from e

    if picks is None:
        console.print("[yellow]Cancelled.[/]")
        return
    for i in picks:
        _download_group(
            console, groups[i], acc, out, out_dir, parquet=parquet, source=source
        )


def _download_choices(groups: list[dict]) -> list[Any]:
    """One choice per group, then the combined choices; a value lists groups."""
    choices: list[Any] = [
        questionary.Choice(g["label"], value=[i]) for i, g in enumerate(groups)
    ]
    no_runs = [i for i, g in enumerate(groups) if g["kind"] != "runs"]
    combined = []
    if 1 < len(no_runs) < len(groups):
        combined.append(
            questionary.Choice("Everything except run data (no FASTQ)", value=no_runs)
        )
    if len(groups) > 1:
        combined.append(
            questionary.Choice("Everything", value=list(range(len(groups))))
        )
    if combined:
        choices += [questionary.Separator(), *combined]
    return choices


def _download_group(
    console: Console,
    g: dict,
    acc: str,
    out: str | None,
    out_dir: Path,
    *,
    parquet: bool,
    source: str | None,
) -> None:
    """Download one group of the picker."""
    if g["kind"] == "metadata":
        cmd_download(acc, out, parquet=parquet, source=source)
        return
    if g["kind"] == "project_supp":
        cmd_download_supplementary(acc, out, parquet=parquet, source=source)
        return
    try:
        with _open_backend(parquet=parquet, source=source) as sq:
            if g["kind"] == "runs":
                _download_run_group(console, sq, g["runs"], out_dir)
                return
            console.print(
                f"Downloading [bold]{len(g['urls'])}[/] file(s) → [bold]{out_dir}/[/]"
            )
            sq.download_files(g["urls"], out_dir, with_pbar=True)
            console.print(f"[green]✓[/] done → [bold]{out_dir}/[/]")
    except RuntimeError as e:
        console.print(f"[red]{e}[/]")
        raise SystemExit(1) from e
    except Exception as e:
        console.print(f"[red]Failed:[/] {e}")
        raise SystemExit(1) from e


# Mesh prefixes cover SRA, ENA, DDBJ/DRA, GSA, BioProjects and GEO samples.
_MESH_ENTITY = {
    ("SRP", "ERP", "DRP", "CRA", "HRA", "PRJ"): "study",
    ("SRR", "ERR", "DRR", "CRR", "HRR"): "srr",
    ("SRX", "ERX", "DRX", "CRX", "HRX"): "srx",
    ("SRS", "ERS", "DRS", "CRS", "HRS", "SAM"): "srs",
    ("GSM",): "gsm",
}
# GEO-derived SRA experiment titles start "GSM123: ...", the GSM<->SRX link.
_GSM_TITLE = re.compile(r"^(GSM\d+)\s*:")
_TARGET_COL = {
    "study": "study",
    "srp": "study",
    "erp": "study",
    "drp": "study",
    "cra": "study",
    "hra": "study",
    "run": "srr",
    "srr": "srr",
    "err": "srr",
    "drr": "srr",
    "crr": "srr",
    "experiment": "srx",
    "srx": "srx",
    "erx": "srx",
    "drx": "srx",
    "crx": "srx",
    "sample": "srs",
    "srs": "srs",
    "ers": "srs",
    "drs": "srs",
    "crs": "srs",
    "gsm": "gsm",
}
_CONVERT_TO_CHOICES = (
    "study",
    "experiment",
    "sample",
    "run",
    "srp",
    "srx",
    "srs",
    "srr",
    "gsm",
    "gse",
    "pmid",
    "doi",
)

_ARCHIVE_ENTITIES = {
    "ena": ("erp", "erx", "err", "ers"),
    "dra": ("drp", "drx", "drr", "drs"),
    "gsa": ("cra", "crx", "crr", "crs"),
}


def _archive_convert_commands() -> tuple[str, ...]:
    """All intra-archive a-to-b command names for ENA/DDBJ/GSA."""
    cmds: list[str] = []
    for tokens in _ARCHIVE_ENTITIES.values():
        cmds += [f"{a}-to-{b}" for a in tokens for b in tokens if a != b]
    return tuple(cmds)


_CONVERT_COMMANDS = (
    "gse-to-gsm",
    "gse-to-srp",
    "gsm-to-gse",
    "gsm-to-srp",
    "gsm-to-srr",
    "gsm-to-srs",
    "gsm-to-srx",
    "srp-to-gse",
    "srp-to-srr",
    "srp-to-srs",
    "srp-to-srx",
    "srr-to-gsm",
    "srr-to-srp",
    "srr-to-srs",
    "srr-to-srx",
    "srs-to-gsm",
    "srs-to-srx",
    "srx-to-srp",
    "srx-to-srr",
    "srx-to-srs",
    "srp-to-pmid",
    "gse-to-pmid",
    "ae-to-pmid",
    "ena-to-pmid",
    "srp-to-doi",
    "gse-to-doi",
    "pmid-to-gse",
    "pmid-to-srp",
    "doi-to-gse",
    "doi-to-srp",
    *_archive_convert_commands(),
)
_SAMPLE_SOURCES = ("GSE", "E-")


def _mesh_column(up: str) -> str | None:
    for prefixes, col in _MESH_ENTITY.items():
        if up.startswith(prefixes):
            return col
    return None


def _mesh_project(
    sq: SeqoutAPIClient, study: str, col: str, up: str, target: str
) -> list[str]:
    rows = _sra_mesh(sq, study)
    if col != "study":
        rows = [r for r in rows if r[col] and r[col].upper() == up]
    return list(dict.fromkeys(r[target] for r in rows if r[target]))  # ordered dedup


def _sra_mesh(sq: SeqoutAPIClient, srp: str) -> list[dict]:
    """study<->run<->experiment<->sample<->gsm rows for one SRA study."""
    runs = sq.fetch_study_runs(srp, full=True)
    exps = sq.fetch_study_experiments(srp)
    srx_samples = {e.accession: (list(e.samples or []) or [None]) for e in exps}
    srx_gsm = {
        e.accession: (m.group(1) if (m := _GSM_TITLE.match(e.title or "")) else None)
        for e in exps
    }
    seen_srx: set[str] = set()
    rows: list[dict] = []
    for r in runs:
        srx = r.experiment_accession
        seen_srx.add(srx)
        rows.extend(
            {
                "study": r.study_accession or srp,
                "srx": srx,
                "srr": r.run_accession,
                "srs": srs,
                "gsm": srx_gsm.get(srx),
            }
            for srs in srx_samples.get(srx, [None])
        )
    for e in exps:  # experiments/samples that carry no runs still map
        if e.accession not in seen_srx:
            rows.extend(
                {
                    "study": srp,
                    "srx": e.accession,
                    "srr": None,
                    "srs": srs,
                    "gsm": srx_gsm.get(e.accession),
                }
                for srs in srx_samples[e.accession]
            )
    return rows


def _gsm_series(sq: SeqoutAPIClient, gsm: str) -> str | None:
    """Return the GEO series (GSE) a GEO sample belongs to."""
    return sq.gsm_series(gsm)


def _study_of(sq: SeqoutAPIClient, acc: str, col: str) -> str | None:
    """Resolve a mesh-source accession to its study root."""
    if col == "study":
        return acc
    if col == "gsm":  # GSM reaches runs through its GEO series link.
        gse = _gsm_series(sq, acc)
        return _resolve_accession(sq, gse, "runs") if gse else None
    return _resolve_run_study(sq, acc)


# reverse literature targets keep these accession prefixes. None means all.
_PUB_TARGET_PREFIX = {"gse": ("GSE",), "srp": ("SRP", "ERP", "DRP")}
# a publication converts to its projects only
_PUB_TARGETS = ("study", *_PUB_TARGET_PREFIX)


def _is_pmid(up: str) -> bool:
    return up.isdigit()


def _is_doi(acc: str) -> bool:
    return acc.startswith("10.") and "/" in acc


def _project_of(sq: SeqoutAPIClient, acc: str, up: str) -> str | None:
    """Return the project/series accession that carries an accession's pubs."""
    if up.startswith(_GEO_PREFIXES) or _mesh_column(up) == "study":
        return acc
    if up.startswith("GSM"):
        return _gsm_series(sq, acc)
    return _resolve_run_study(sq, acc)


def _accession_pubs(sq: SeqoutAPIClient, acc: str, up: str, kind: str) -> list[str]:
    """Forward: the publication ids of an accession (kind = 'pmid' or 'doi')."""
    proj = _project_of(sq, acc, up)
    if not proj:
        return []
    try:
        meta = sq.fetch_project_metadata(proj)
    except Exception:
        return []
    ordered = [getattr(meta, kind, None)]  # flat id first, then per-publication
    ordered += [getattr(p, kind, None) for p in (meta.publications or [])]
    return list(dict.fromkeys(v for v in ordered if v))


def _publication_projects(
    sq: SeqoutAPIClient, acc: str, up: str, target: str
) -> list[str]:
    """Reverse: the projects linked to a publication id, filtered by target."""
    res = (
        sq.find_publication(pmid=acc) if up.isdigit() else sq.find_publication(doi=acc)
    )
    prefixes = _PUB_TARGET_PREFIX.get(target)
    accs = [
        p.accession
        for p in res.projects
        if not prefixes or p.accession.upper().startswith(prefixes)
    ]
    return list(dict.fromkeys(accs))


def _convert_special(
    sq: SeqoutAPIClient, acc: str, up: str, to_kind: str
) -> list[str] | None:
    """
    Non-mesh conversions (literature, GEO-family samples, GEO-series resolve).

    Returns the result list, or None to fall through to the study mesh.
    """
    if _is_pmid(up) or _is_doi(acc):
        if to_kind not in _PUB_TARGETS:
            return None
        return _publication_projects(sq, acc, up, to_kind)
    if to_kind in ("pmid", "doi"):
        return _accession_pubs(sq, acc, up, to_kind)
    if to_kind in ("sample", "gsm") and up.startswith(_SAMPLE_SOURCES):
        return [s.accession for s in sq.fetch_samples(acc)]
    if to_kind == "gse":
        geo = (
            _gsm_series(sq, acc)
            if up.startswith("GSM")
            else _resolve_accession(sq, acc, "geo")
        )
        return [geo] if geo else []
    return None


def _convert_one(
    sq: SeqoutAPIClient, acc: str, up: str, to_kind: str, console: Console
) -> list[str]:
    special = _convert_special(sq, acc, up, to_kind)
    if special is not None:
        return special

    target = _TARGET_COL.get(to_kind)
    col = _mesh_column(up) if target else None
    result = None
    if target and col is not None:
        study = _study_of(sq, acc, col)
        if not study:
            console.print(f"[yellow]{acc}: couldn't resolve to a study.[/]")
            return []
        result = _mesh_project(sq, study, col, up, target)
    elif target and up.startswith(_SAMPLE_SOURCES):
        study = _resolve_accession(sq, acc, "runs")
        if study and target == "study":
            result = [study]  # linked project itself needs no mesh
        elif study:
            result = _mesh_project(sq, study, "study", up, target)

    if result is None:
        console.print(f"[yellow]{acc}: → {to_kind} not supported for this source.[/]")
        return []
    return result


def cmd_convert(
    accessions: list[str],
    to_kind: str,
    save_to: str | None,
    *,
    parquet: bool = False,
    source: str | None = None,
) -> None:
    console = Console()
    pairs: list[tuple[str, str]] = []
    try:
        with (
            _open_backend(parquet=parquet, source=source) as sq,
            console.status("[bold]Resolving…[/]"),
        ):
            for raw in accessions:
                acc = raw.strip()
                results = _convert_one(sq, acc, acc.upper(), to_kind, console)
                pairs.extend((acc, r) for r in results)
    except Exception as e:
        console.print(f"[red]Failed:[/] {e}")
        raise SystemExit(1) from e

    if not pairs:
        console.print("[yellow]No results.[/]")
        return
    if save_to:
        Path(save_to).write_text("\n".join(f"{a}\t{b}" for a, b in pairs) + "\n")
        console.print(f"[green]✓[/] wrote {len(pairs)} row(s) → [bold]{save_to}[/]")
        return
    table = Table(box=None)
    table.add_column("input", style="dim")
    table.add_column(to_kind)
    for a, b in pairs:
        table.add_row(a, b)
    console.print(table)


def cmd_pmid(ident: str, *, parquet: bool = False, source: str | None = None) -> None:
    console = Console()
    ident = ident.strip()
    is_doi = _is_doi(ident)
    try:
        with (
            _open_backend(parquet=parquet, source=source) as sq,
            console.status(f"[bold]Looking up {ident}…[/]"),
        ):
            res = (
                sq.find_publication(doi=ident)
                if is_doi
                else sq.find_publication(pmid=ident)
            )
    except Exception as e:
        console.print(f"[red]Failed:[/] {e}")
        raise SystemExit(1) from e

    if not res.pmid and not res.projects:
        console.print(f"[yellow]No publication found for {ident}.[/]")
        return

    body = f"[bold]{res.title or '(title unavailable)'}[/]"
    meta = [
        b
        for b in (
            res.journal,
            f"PMID {res.pmid}" if res.pmid else None,
            f"doi:{res.doi}" if res.doi else None,
        )
        if b
    ]
    if meta:
        body += "\n[dim]" + "  ·  ".join(meta) + "[/]"
    panel = Panel(body, title="publication", border_style="green", expand=False)

    table = Table(
        title=f"{res.total_projects} linked dataset(s)",
        title_style="bold",
        header_style="bold green",
    )
    table.add_column("accession", style="bold cyan", no_wrap=True)
    table.add_column("src", no_wrap=True)
    table.add_column("title", overflow="fold")
    for p in res.projects:
        table.add_row(p.accession, p.source or "—", p.title or "—")
    _page(console, panel, table)


def cmd_author(name: str, *, parquet: bool = False, source: str | None = None) -> None:
    console = Console()
    name = name.strip()
    try:
        with (
            _open_backend(parquet=parquet, source=source) as sq,
            console.status(f"[bold]Finding datasets by {name}…[/]"),
        ):
            resp = sq.search_author_projects(name)
    except Exception as e:
        console.print(f"[red]Failed:[/] {e}")
        raise SystemExit(1) from e

    if not resp.results:
        console.print(f"[yellow]No datasets found for author '{name}'.[/]")
        return

    renderables: list[object] = []
    if resp.institutes:
        top = "  ·  ".join(f"{i.name} ({i.count})" for i in resp.institutes[:8])
        renderables.append(Panel(top, title="institutes", border_style="dim"))
    renderables.append(
        _results_table(f"{resp.total} dataset(s) linked to '{name}'", resp.results)
    )
    _page(console, *renderables)


def run_norm(
    accession: str,
    model_spec: str | None,
    port: int | None = None,
    base_url: str | None = None,
) -> None:
    console = Console()

    try:
        with console.status("[bold]Fetching samples…[/]") as status:
            records = build_records(
                connect_to_seqout(backend="api"),
                accession,
                on_progress=lambda m: status.update(f"[bold]{m}…[/]"),
            )
    except ValueError as e:
        console.print(f"[red]Error:[/] {e}")
        raise SystemExit(1) from e
    except Exception as e:
        console.print(f"[red]Failed to fetch samples for {accession}:[/] {e}")
        raise SystemExit(1) from e

    if not records:
        console.print(f"[yellow]No samples found for {accession}.[/]")
        raise SystemExit(1)

    # --base-url wins, then an already-running server, then --model
    detected = False
    if base_url is not None:
        try:
            engine, engine_name, model_name = engine_from_base_url(base_url)
        except EngineError as e:
            console.print(f"[red]{e}[/]")
            raise SystemExit(1) from e
        detected = True
    else:
        found = autodetect_engine(port)
        if found is not None:
            engine, engine_name, model_name = found
            detected = True
        else:
            engine_name, model_name = parse_model_spec(model_spec)
            engine = make_engine(engine_name, model_name, port=port)

    label = f"[dim]Engine:[/] {engine_name}   [dim]Model:[/] {model_name}"
    if detected:
        label += "   [green](detected running server)[/]"
    console.print(label)

    # Prompt for an HF token only before a private or gated repo download.
    repo = engine.hf_repo()
    if (
        repo
        and not hf_token_from_env()
        and sys.stdin.isatty()
        and hf_repo_is_private(repo)
    ):
        console.print(
            f"[yellow]{repo} looks private/gated on HuggingFace.[/] "
            "Paste an access token (from https://huggingface.co/settings/tokens), "
            "or leave blank to skip."
        )
        token = Prompt.ask("  HF token", password=True, default="", show_default=False)
        if token.strip():
            set_hf_token(token.strip())

    try:
        with console.status("[bold]Preparing model…[/]") as status:
            engine.ensure_ready(status=lambda m: status.update(f"[bold]{m}…[/]"))
    except EngineError as e:
        console.print(f"\n[red]Cannot run inference:[/]\n{e}")
        raise SystemExit(1) from e
    except Exception as e:
        console.print(f"\n[red]Failed to prepare the model:[/] {e}")
        raise SystemExit(1) from e

    console.print()

    def cell(value: object) -> str:
        return str(value) if value is not None else "[dim]null[/]"

    def invalid_panel(sample: str, raw: str) -> None:
        console.print(
            Panel(
                raw[:400] or "[dim](empty response)[/]",
                title=f"[yellow]{sample}: no valid JSON[/]",
                border_style="yellow",
            )
        )

    def normalize(record: SampleRecord) -> tuple[dict[str, str] | None, str]:
        try:
            raw = engine.chat(SYS_PROMPT, record.user_prompt())
            return parse_labels(raw), raw
        except Exception as e:
            return None, f"<error: {e}>"

    if len(records) == 1:
        r = records[0]
        with console.status(f"[bold]Normalising {r.sample}…[/]"):
            labels, raw = normalize(r)
        if labels is None:
            invalid_panel(r.sample, raw)
            return
        table = Table(
            title=r.sample,
            show_lines=False,
            header_style="bold green",
            title_style="bold",
        )
        table.add_column("field", style="cyan", no_wrap=True)
        table.add_column("value", overflow="fold")
        for f in LABEL_FIELDS:
            table.add_row(f, cell(labels.get(f)))
        console.print(table)
        return

    def build_table() -> Table:
        t = Table(title="Normalised labels", show_lines=True, header_style="bold green")
        t.add_column("sample", style="bold cyan", no_wrap=True)
        for f in LABEL_FIELDS:
            t.add_column(f, overflow="fold")
        return t

    def add_result_row(t: Table, sample: str, labels: dict[str, str] | None) -> None:
        if labels is None:
            t.add_row(sample, *(["[red]—[/]"] * len(LABEL_FIELDS)))
        else:
            t.add_row(sample, *(cell(labels.get(f)) for f in LABEL_FIELDS))

    invalid: list[tuple[str, str]] = []
    live_table = build_table()
    n = len(records)
    with Live(
        live_table, console=console, transient=True, refresh_per_second=12
    ) as live:
        for i, r in enumerate(records, 1):
            labels, raw = normalize(r)
            if labels is None:
                invalid.append((r.sample, raw))
            add_result_row(live_table, r.sample, labels)
            live_table.caption = f"normalised {i}/{n}"
            live.update(live_table)

    # The final table needs its own width because the live render is transient.
    live_table.caption = None
    min_width = 14 * (len(LABEL_FIELDS) + 1)
    target = console if console.size.width >= min_width else Console(width=min_width)
    target.print(live_table)

    for sample, raw in invalid:
        invalid_panel(sample, raw)


_PARQUET_SOURCE_FILE = Path.home() / ".config" / "seqout" / "parquet_source"


def _is_url(s: str) -> bool:
    return s.startswith(("http://", "https://"))


def _normalize_source(source: str) -> str:
    """Strip a URL's trailing slash, or expand a local path to absolute."""
    if _is_url(source):
        return source.rstrip("/")
    return str(Path(source).expanduser().resolve())


def _load_parquet_source() -> str | None:
    try:
        return _PARQUET_SOURCE_FILE.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _save_parquet_source(source: str) -> None:
    _PARQUET_SOURCE_FILE.parent.mkdir(parents=True, exist_ok=True)
    _PARQUET_SOURCE_FILE.write_text(source + "\n", encoding="utf-8")


def _resolve_parquet_source(arg: str | None) -> str:
    """Resolve the parquet source: --source flag > env > persisted > default URL."""
    if arg:
        return _normalize_source(arg)
    env = os.environ.get("SEQOUT_PARQUET_SOURCE")
    if env:
        return _normalize_source(env)
    return _load_parquet_source() or PARQUET_DUMP_BASE_URL


def _open_backend(
    *, parquet: bool = False, source: str | None = None
) -> SeqoutAPIClient | SeqoutParquetClient:
    """Open the API client or the configured Parquet backend."""
    if parquet:
        client = SeqoutParquetClient()
        client.set_source(_resolve_parquet_source(source))
        return client
    return connect_to_seqout(backend="api")


def cmd_parquet(args: argparse.Namespace) -> None:
    console = Console()

    if args.pq_command == "download":
        cmd_pq_download(args, console)
    elif args.pq_command == "query":
        cmd_pq_query(args, console)
    elif args.pq_command == "show":
        cmd_pq_show(args, console)
    elif args.pq_command == "set-source":
        cmd_pq_set_source(args, console)
    else:
        console.print("[yellow]No parquet command specified.[/]")
        console.print("Available: download, query, show, set-source")
        raise SystemExit(1)


def cmd_pq_download(args: argparse.Namespace, console: Console) -> None:
    output_dir = args.output_dir
    files = args.files or _ALL_PARQUET_FILES
    source = _resolve_parquet_source(args.source)
    if not _is_url(source):  # local directories cannot be downloaded
        source = PARQUET_DUMP_BASE_URL
        console.print(f"[dim]Source is a local dir; downloading from {source}[/]")
    try:
        status_ctx = (
            contextlib.nullcontext()
            if args.with_pbar
            else console.status(f"[bold]Downloading {len(files)} parquet file(s)…[/]")
        )
        with status_ctx:
            SeqoutParquetClient(base_url=source).download_parquet_files(
                output_dir=output_dir,
                files=files,
                num_workers=args.num_workers,
                with_pbar=args.with_pbar,
            )
    except Exception as e:
        console.print(f"[red]Failed to download parquet files:[/] {e}")
        raise SystemExit(1) from e
    console.print(
        f"[green]✓[/] downloaded [bold]{len(files)}[/] parquet file(s) "
        f"→ [bold]{output_dir}/[/]"
    )


def cmd_pq_query(args: argparse.Namespace, console: Console) -> None:
    source = _resolve_parquet_source(args.source)
    sql = args.sql
    limit = args.limit
    try:
        sq = SeqoutParquetClient()
        sq.set_source(source)
        result = sq.execute_query(sql)
        rows = result.fetchmany(limit)
        cols = [desc[0] for desc in result.description] if result.description else []
        if not rows:
            console.print("[yellow]Query returned no rows.[/]")
            return
        if args.csv:
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(cols)
            w.writerows(rows)
            sys.stdout.write(buf.getvalue())
        else:
            table = Table(
                title=f"Query result ({len(rows)} row(s))",
                header_style="bold green",
            )
            for col in cols:
                table.add_column(str(col), overflow="fold")
            for row in rows:
                display = [str(v) if v is not None else "[dim]null[/]" for v in row]
                table.add_row(*display)
            console.print(table)
            if len(rows) >= limit:
                msg = (
                    f"[dim]Showing first {limit} rows. Increase --limit to see more.[/]"
                )
                console.print(msg)
    except Exception as e:
        console.print(f"[red]Query failed:[/] {e}")
        raise SystemExit(1) from e


def cmd_pq_show(args: argparse.Namespace, console: Console) -> None:
    source = _resolve_parquet_source(args.source)
    accession = args.accession
    try:
        sq = SeqoutParquetClient()
        sq.set_source(source)

        if args.samples:
            samples = sq.fetch_samples(accession)
            if not samples:
                console.print(f"[yellow]No samples found for {accession}.[/]")
                return
            table = Table(
                title=f"Samples for {accession}",
                header_style="bold green",
            )
            table.add_column("accession", style="bold cyan", no_wrap=True)
            table.add_column("title", overflow="fold")
            table.add_column("organism", no_wrap=True)
            for s in samples:
                if isinstance(s, GeoSample):
                    org = (s.channels[0].organism if s.channels else None) or "—"
                else:
                    org = s.organism or "—"
                table.add_row(s.accession, s.title or "—", org)
            console.print(table)
        elif args.experiments:
            experiments = sq.fetch_experiments(accession)
            if not experiments:
                console.print(f"[yellow]No experiments found for {accession}.[/]")
                return
            table = Table(
                title=f"Experiments for {accession}",
                header_style="bold green",
            )
            table.add_column("accession", style="bold cyan", no_wrap=True)
            table.add_column("strategy", no_wrap=True)
            table.add_column("platform", no_wrap=True)
            table.add_column("instrument", overflow="fold")
            for e in experiments:
                table.add_row(
                    e.accession,
                    e.library_strategy,
                    e.platform,
                    e.instrument_model,
                )
            console.print(table)
        else:
            study = sq.fetch_study(accession)
            orgs = ", ".join(study.organisms or []) or "[dim]—[/]"
            console.print(
                Panel(
                    f"[bold]{study.title}[/]\n"
                    f"[dim]{study.accession}[/]  •  "
                    f"organisms: {orgs}  •  "
                    f"{study.num_experiments} experiments, "
                    f"{study.num_samples} samples",
                    border_style="cyan",
                    expand=False,
                )
            )
    except Exception as e:
        console.print(f"[red]Failed to fetch from parquet:[/] {e}")
        raise SystemExit(1) from e


def cmd_pq_set_source(args: argparse.Namespace, console: Console) -> None:
    source = _normalize_source(args.source)
    if not _is_url(source) and not Path(source).is_dir():
        console.print(f"[red]Not a URL or an existing directory:[/] {args.source}")
        raise SystemExit(1)
    _save_parquet_source(source)
    console.print(f"[green]✓[/] parquet source set to [bold]{source}[/]")
    console.print(
        "[dim]Used by 'parquet query/show/download'. "
        "Override per-command with --source.[/]"
    )


if __name__ == "__main__":
    main()
