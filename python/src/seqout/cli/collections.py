"""
The seqout collection command: the study table of a collection, filtered.

A filter is validated against the client method's own keyword arguments, so a
filter the server gains needs no change here.
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args

from seqout.cli.save import FORMATS, save_rows
from seqout.cohort import check_names
from seqout.seqout import connect_to_seqout

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

# each view, and the argument that names one collection in it
VIEWS: dict[str, str | None] = {
    "single-cell": None,
    "spatial": None,
    "perturbation": None,
    "longread": None,
    "disease": "collection",
    "tissue": "term",
    "country": "code",
}
_PAGING = frozenset({"limit", "offset"})
_TRUE, _FALSE = frozenset({"true", "yes", "1"}), frozenset({"false", "no", "0"})


def add_parser(sub: Any) -> None:
    """Register the collection subcommand."""
    p = sub.add_parser(
        "collection",
        help="list the studies of a collection (single-cell, spatial, disease, ...)",
        description=(
            "List the studies of one collection of seqout.org. Name the "
            "collection, then narrow it with -f NAME=VALUE. "
            "Add --facets to see the filter names and their values."
        ),
    )
    p.add_argument(
        "view",
        choices=sorted(VIEWS),
        metavar="COLLECTION",
        help=(
            "single-cell, spatial, perturbation or longread: these take no KEY. "
            "disease, tissue or country: these need one"
        ),
    )
    p.add_argument(
        "key",
        nargs="?",
        metavar="KEY",
        help=(
            "the disease, tissue or country to list, "
            "e.g. `disease cancer`, `tissue lung`, `country IN`"
        ),
    )
    p.add_argument(
        "-f",
        "--filter",
        dest="filters",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help=(
            "keep the studies where NAME is VALUE, e.g. -f tissue=kidney. "
            "Repeat it for more filters"
        ),
    )
    p.add_argument(
        "--facets",
        action="store_true",
        help=(
            "list the filter names of this collection, each value and its "
            "study count, and print no studies"
        ),
    )
    p.add_argument(
        "-n",
        "--limit",
        type=int,
        default=100,
        metavar="N",
        help="studies to return. 0 returns every match (default: 100)",
    )
    p.add_argument(
        "-o",
        "--saveto",
        dest="save_to",
        type=Path,
        metavar="FILE",
        help=f"write to FILE ({FORMATS}). Without it, print TSV",
    )


def _coerce(name: str, raw: str, annotation: Any) -> Any:
    kinds = set(get_args(annotation)) or {annotation}
    if bool in kinds:
        low = raw.lower()
        if low not in _TRUE | _FALSE:
            msg = f"{name} takes true or false, not {raw!r}"
            raise SystemExit(msg)
        return low in _TRUE
    if int in kinds:
        try:
            return int(raw)
        except ValueError:
            msg = f"{name} takes a whole number, not {raw!r}"
            raise SystemExit(msg) from None
    return raw


def parse_filters(
    method: Callable[..., Any], pairs: list[str], see: str = "--facets"
) -> dict[str, Any]:
    """Turn NAME=VALUE pairs into the keyword arguments that method declares."""
    allowed = {
        p.name: p.annotation
        for p in inspect.signature(method).parameters.values()
        if p.kind is p.KEYWORD_ONLY and p.name not in _PAGING
    }
    out: dict[str, Any] = {}
    for pair in pairs:
        name, sep, raw = pair.partition("=")
        name = name.strip().replace("-", "_")
        if not sep:
            msg = f"a filter is NAME=VALUE, not {pair!r}"
            raise SystemExit(msg)
        try:
            check_names([name], allowed, "filter", see)
        except ValueError as e:
            raise SystemExit(str(e)) from None
        out[name] = _coerce(name, raw.strip(), allowed[name])
    return out


def cmd_collection(args: argparse.Namespace) -> None:
    """Run seqout collection."""
    stem, key_name = args.view.replace("-", ""), VIEWS[args.view]
    if key_name and not args.key:
        msg = f"collection {args.view} needs a {key_name}"
        raise SystemExit(msg)
    if not key_name and args.key:
        msg = (
            f"collection {args.view} takes no key; "
            f"pass filters with -f NAME=VALUE (got {args.key!r})"
        )
        raise SystemExit(msg)
    if args.facets and args.filters:
        msg = (
            "--facets lists unfiltered collection counts and cannot be combined with -f"
        )
        raise SystemExit(msg)
    key = [args.key] if key_name else []
    with connect_to_seqout(backend="api") as sq:
        method = getattr(sq, f"fetch_{stem}_projects")
        see = f"seqout collection {' '.join([args.view, *key])} --facets"
        filters = parse_filters(method, args.filters, see)
        try:
            if args.facets:
                result = getattr(sq, f"fetch_{stem}_facets")(*key)
            else:
                result = method(*key, **filters, limit=args.limit or None)
        except Exception as e:
            msg = f"Failed: {e}"
            raise SystemExit(msg) from e
    if args.facets:
        if args.save_to is not None:
            facet_rows = [
                {"facet": name, "value": v.value, "studies": v.studies}
                for name, values in result.items()
                for v in values
            ]
            save_rows(facet_rows, args.save_to)
            return
        for name, values in result.items():
            sys.stdout.write(f"== {name} ({len(values)}) ==\n")
            for v in values:
                sys.stdout.write(f"  {v.value}\t{v.studies}\n")
        return
    rows = result.model_dump(mode="json")
    sys.stderr.write(f"{len(rows)} of {result.total} studies\n")
    if rows or args.save_to is not None:
        save_rows(rows, args.save_to)
