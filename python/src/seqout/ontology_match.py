"""
Match a submitter's free-text label to an ontology term.

Mirrors `R/R/ontology_match.R`. Both read their cases from
`R/tests/testthat/fixtures/ontology-labels.json`, so a new abbreviation or
rule is added there first.
"""

from __future__ import annotations

import functools
import re
from typing import TYPE_CHECKING, Any

from seqout.constants import ONTOLOGIES

if TYPE_CHECKING:
    from collections.abc import Callable

# abbreviations the graph lacks, or reads as a cell type only beside a marker
ABBREVIATIONS: dict[str, str] = {
    "mono": "monocyte",
    "cmo": "classical monocyte",
    "ncmo": "non classical monocyte",
    "imo": "intermediate monocyte",
    "cdc1": "conventional dendritic",
    "cdc2": "conventional dendritic",
    "tcell": "t",
    "bcell": "b",
    "mph": "macrophage",
    "prog": "progenitor",
    "macro": "macrophage",
    "mac": "macrophage",
    "neut": "neutrophil",
    "neutro": "neutrophil",
    "eos": "eosinophil",
    "baso": "basophil",
    "eryth": "erythrocyte",
    "ery": "erythrocyte",
    "rbc": "erythrocyte",
    "mk": "megakaryocyte",
    "mega": "megakaryocyte",
    "nk": "natural killer",
    "ink": "immature natural killer",
    "mnk": "mature natural killer",
    "nkt": "natural killer t",
    "dc": "dendritic",
    "cdc": "conventional dendritic",
    "pdc": "plasmacytoid dendritic",
    "mdc": "myeloid dendritic",
    "tcm": "central memory t",
    "tem": "effector memory t",
    "temra": "effector memory cd45ra t",
    "trm": "tissue resident memory t",
    "ctl": "cytotoxic t",
    "tfh": "follicular helper t",
    "gdt": "gamma delta t",
    "dnt": "double negative t",
    "treg": "regulatory t",
    "hsc": "hematopoietic stem",
    "hspc": "hematopoietic stem",
    "ilc": "innate lymphoid",
    "pb": "plasmablast",
    "asc": "antibody secreting",
    "pc": "plasma",
    "prolif": "proliferating",
    "mem": "memory",
    "eff": "effector",
    "endo": "endothelial",
    "epi": "epithelial",
    "fib": "fibroblast",
    "fibro": "fibroblast",
    "smc": "smooth muscle",
    "pt": "proximal tubule epithelial",
    "podo": "podocyte",
    "lymph": "lymphocyte",
}

# same table as the R client. A library transliteration does not agree with it
_ASCII = str.maketrans(
    {
        "\u03b1": " alpha ",
        "\u03b2": " beta ",
        "\u03b3": " gamma ",
        "\u03b4": " delta ",
        **dict(
            zip(
                "\u00ef\u00ee\u00ed\u00ec\u00e9\u00e8\u00ea\u00eb\u00e0\u00e2\u00e4\u00e1\u00f4\u00f6\u00f3\u00f2\u00fb\u00fc\u00fa\u00f9\u00e7\u00f1",
                "iiiieeeeaaaaoooouuuucn",
                strict=True,
            )
        ),
    }
)
# the longest label or query the server takes
MAX_LENGTH = 200

# counted, these put "CD4 T" closer to "cd4 cd8 t cell" than to its own term
_FILLER = frozenset({"positive", "alpha", "beta", "thymus", "derived", "human"})
# names that end a label, so no "cell" is appended
_NOUN = re.compile(
    r"(cyte|blast|phil|phage|cell|platelet|neuron|glia|mait|treg|thymocyte)$"
)
_CLUSTER_PREFIX = re.compile(r"(?i)^(c|cl|cluster)?\s*\d+\s*[:_.\-]\s*(?=\D)")
_SPLIT = re.compile(r"[^a-z0-9]+")
_PLURAL = re.compile(r"(?<=[a-z]{2})(?<![sui])s$")
_CAMEL = re.compile(r"(?<=[a-z]{3})(?=[A-Z][a-z])")
_T_SUBSET = re.compile(r"^cd[48]\b")
_MINUS = re.compile(r"(?<=[A-Za-z0-9])-(?=[\s/,;)]|$)")
# "CD3-CD56+": the minus signs the first marker. After CD4 or CD8 only in "CD4-CD8-"
_INNER_MINUS = re.compile(
    r"(?i)\b(?:(cd[48])-(?=[a-z]*\d[a-z0-9]*-)"
    r"|(?!cd[48]-)(cd\d+[a-z]{0,2}|lin)-(?=[a-z]*\d[a-z0-9]*[+-]|hla-))"
)
_GLUED = re.compile(r"(?i)\b(cd[48](?=t\b)|[bt](?=(?:naive|mem|memory)\b))(\w+)")
# heads of another lineage: "CD8 DC" and "CD4 Mono" are not T cells
_OTHER_LINEAGE = frozenset(
    {
        "dendritic",
        "killer",
        "lymphoid",
        "myeloid",
        "mast",
        "plasma",
        "stem",
        "epithelial",
        "endothelial",
        "stromal",
    }
)
_LINEAGE_LETTER = frozenset({"t", "b"})


def _tokens(text: str) -> list[str]:
    return [t for t in _SPLIT.split(text.lower()) if t]


def normalise(label: str) -> str:
    """
    Rewrite a deposited label towards the way an ontology names the cell.

    "CD14 Mono" becomes "cd14 monocyte", "CD4 TCM" becomes
    "cd4 central memory t cell", "12_B cells" becomes "b cell".
    """
    text = _CLUSTER_PREFIX.sub("", label.strip()).translate(_ASCII)
    # "CD16-" is not "CD16+": a marker's last minus is a word, its plus is not
    text = _MINUS.sub(" negative ", _INNER_MINUS.sub(r"\1\2 negative ", text))
    # "Bnaive", "Tmem" and "CD4T" run the lineage into its neighbour
    text = _GLUED.sub(r"\1 \2", text)
    # "PlasmaCells" is two words. "pDC", "gdT" and "ncMo" are one
    text = _CAMEL.sub(" ", text)
    out: list[str] = []
    for raw in _tokens(text):
        token = raw if raw in ABBREVIATIONS else _PLURAL.sub("", raw)
        out.extend(ABBREVIATIONS.get(token, token).split())
    # "NK_1", "CD4 Naive C": a number or letter at the end is a sub-cluster
    while len(out) > 1 and (
        out[-1].isdigit()
        or (len(out[-1]) == 1 and out[-1] not in _LINEAGE_LETTER)
        or (out[-1] in _LINEAGE_LETTER and _NOUN.search(out[-2]))
    ):
        out.pop()
    # a cluster number or letter is not a name, and "7 cell" finds something
    if not any(t in _LINEAGE_LETTER or sum(c.isalpha() for c in t) > 1 for t in out):
        return ""
    # "CD4 Naive" names a T cell but does not say so. "CD4 Mono" names a monocyte
    if (
        _T_SUBSET.match(out[0])
        and "t" not in out
        and not any(t in _OTHER_LINEAGE or _NOUN.search(t) for t in out[1:])
    ):
        out.append("t")
    # "Monocyte CD14+" says what the cell is. "CD4 Naive T" has not
    if out[-1] in _LINEAGE_LETTER or not any(_NOUN.search(t) for t in out):
        out.append("cell")
    # "cells" says nothing about which
    return "" if out == ["cell"] else " ".join(out)


def check_ontology(ontology: str | None) -> str | None:
    """Spell an ontology the way the server does, and refuse one it lacks."""
    if not ontology:
        return None
    known = {o.lower(): o for o in ONTOLOGIES}
    if ontology.strip().lower() not in known:
        msg = f"{ontology!r} is not an ontology in the graph: {', '.join(ONTOLOGIES)}"
        raise ValueError(msg)
    return known[ontology.strip().lower()]


def _signed(tokens: list[str]) -> set[str]:
    """
    Words as a set, less the filler, with each "negative" bound to its marker.

    Loose words read "CD14- CD16+" as "CD14+ CD16-": both hold cd14,
    cd16 and negative.
    """
    kept: list[str] = []
    for word in tokens:
        if word == "negative" and kept:
            kept[-1] = kept[-1].rstrip("-") + "-"
        elif word not in _FILLER:
            kept.append(word)
    return set(kept)


def contradicts(query: str, name: str) -> bool:
    """
    Whether a term name negates a marker the query only names.

    The graph files "cd16 monocyte" under the CD16-negative classical monocyte:
    a synonym that lost its minus. Its other names give it away.
    """
    theirs = _signed(_tokens(name))
    return any(f"{word}-" in theirs for word in _signed(_tokens(query)))


def similarity(label: str, name: str) -> float:
    """
    Share of the words of a label and a term name that the two have in common.

    Both are compared as sets of words, less the filler an ontology adds.
    """
    a = _signed(_tokens(label))
    b = _signed(_tokens(name))
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def ids_in(xrefs: list[str], ontology: str | None) -> list[str]:
    """Keep the CURIEs of one ontology, or all of them when none is named."""
    if not ontology:
        return list(xrefs)
    # CVCL_0030 has no colon, so the prefix ends at whichever comes first
    return [x for x in xrefs if re.split(r"[:_]", x, maxsplit=1)[0] == ontology]


def best(
    query: str,
    candidates: list[dict[str, Any]],
    ontology: str | None,
    min_score: float,
) -> dict[str, Any] | None:
    """
    Pick the candidate term that reads most like the query.

    Candidates arrive in the server's order, best first, and that order breaks a
    tie. None when nothing in the ontology reaches `min_score`.
    """
    # a term with a name that negates the query is rejected under every name
    negated = {
        i
        for c in candidates
        if contradicts(query, c["name"])
        for i in ids_in(c.get("xrefs") or [], ontology)
    }
    scored = [
        (similarity(query, c["name"]), -i, c)
        for i, c in enumerate(candidates)
        if (ids := ids_in(c.get("xrefs") or [], ontology)) and negated.isdisjoint(ids)
    ]
    if not scored:
        return None
    score, _, chosen = max(scored, key=lambda s: s[:2])
    if score < min_score:
        return None
    return {
        "name": chosen["name"],
        "id": ",".join(ids_in(chosen["xrefs"], ontology)),
        "score": round(score, 3),
    }


def named_by(
    words: str, candidates: list[dict[str, Any]], ontology: str | None
) -> dict[str, Any] | None:
    """
    Find the first candidate whose name is these words and no others.

    "cell" and the ontology's filler do not count: "natural killer" is
    "natural killer cell", and "cd14 monocyte" is "cd14 positive monocyte".
    """
    want = _signed(words.split()) - {"cell"}
    for c in candidates:
        ids = ids_in(c.get("xrefs") or [], ontology)
        if ids and want and _signed(_tokens(c["name"])) - {"cell"} == want:
            return {"name": c["name"], "id": ",".join(ids)}
    return None


def _keep_known(
    words: list[str], search: Callable[[str], list[dict[str, Any]]]
) -> tuple[str, list[dict[str, Any]]] | None:
    """Keep each word, in turn, only while some term has every word kept."""
    kept: list[str] = []
    found: list[dict[str, Any]] = []
    for word in words:
        if word == "cell":
            continue
        # sorted: the search ignores word order, so one spelling serves both passes
        trial = sorted([*kept, word])
        flat = " ".join(trial).split()
        signs = {t for t in _signed(flat) if t.endswith("-")}
        # "b" alone finds genes. "plasmablast cell" finds nothing
        spellings = [sorted([*trial, "cell"]), trial] if "cell" in words else [trial]
        for spelling in spellings:
            # the search forgives a letter or two, and "hla" is not "hl"
            got = [
                c
                for c in search(" ".join(spelling))
                if set(flat) <= set(_tokens(c["name"]))
                and signs <= _signed(_tokens(c["name"]))
            ]
            if got:
                kept.append(word)
                found = got
                break
    if not found:
        return None
    return " ".join(sorted(kept)), found


def _items(text: str) -> list[str]:
    """Words in order, once each. A marker and its "negative" are one item."""
    words = re.sub(r" negative\b", "\rnegative", text).split(" ")
    return [w.replace("\r", " ") for w in dict.fromkeys(words) if w]


def reductions(
    query: str, search: Callable[[str], list[dict[str, Any]]]
) -> list[tuple[str, list[dict[str, Any]]]]:
    """
    Set aside the words of a query that no term name holds.

    "cd14 cd163 hla drhi monocyte" names a monocyte by markers the ontology
    has no term for. A word stays only while some term still has every word
    kept so far, so the order of the tries decides between two words that do not
    go together: from the right the noun is kept ("... monocyte"), from the
    left the lineage is ("b intermediate"). Both are returned, noun-first
    first, then each again without its markers, each with the terms found for
    it and without "cell", which not every term spells out.
    `search` returns the terms that hold every word of a query.
    """
    words = _items(query)
    # the two passes share most of their lookups
    once = functools.cache(search)

    out: dict[str, list[dict[str, Any]]] = {}
    for order in (words[::-1], words):
        reduced = _keep_known(order, once)
        if reduced:
            out.setdefault(*reduced)
    # a marker known only inside longer names is set aside too ("cd56 natural killer")
    for kept in list(out):
        plain = [w for w in _items(kept) if not any(c.isdigit() for c in w)]
        if plain and len(plain) < len(_items(kept)):
            reduced = _keep_known([*plain, *(w for w in words if w == "cell")], once)
            if reduced:
                out.setdefault(*reduced)
    return list(out.items())
