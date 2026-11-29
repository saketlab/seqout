"""Match free-text labels to ontology terms. The R client shares the cases."""

import json
from pathlib import Path

import pandas as pd
import pytest
import requests

from seqout import ontology_match as om
from seqout.clients.api import SeqoutAPIClient
from seqout.clients.parquet import SeqoutParquetClient
from seqout.exception import SeqoutError

_FIXTURE_PATH = (
    Path(__file__).parents[2] / "R/tests/testthat/fixtures/ontology-labels.json"
)
if not _FIXTURE_PATH.exists():
    pytest.skip("shared R fixtures not present in sdist", allow_module_level=True)
FIXTURE = json.loads(_FIXTURE_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize(("label", "expected"), FIXTURE["normalise"])
def test_normalise(label, expected):
    assert om.normalise(label) == expected


def test_every_abbreviation_has_a_shared_case():
    covered = {label.lower() for label, _ in FIXTURE["normalise"]}
    assert set(om.ABBREVIATIONS) <= covered


def test_normalising_twice_changes_nothing_more():
    for _, once in FIXTURE["normalise"]:
        assert om.normalise(once) == once


@pytest.mark.parametrize(("label", "name", "expected"), FIXTURE["similarity"])
def test_similarity(label, name, expected):
    assert om.similarity(label, name) == pytest.approx(expected)
    # word overlap does not depend on which side is the label
    assert om.similarity(name, label) == pytest.approx(expected)


@pytest.mark.parametrize("case", FIXTURE["best"], ids=lambda c: c["why"])
def test_best(case):
    got = om.best(
        case["query"], case["candidates"], case["ontology"], case["min_score"]
    )
    assert got == case["expect"]


@pytest.mark.parametrize("case", FIXTURE["reductions"], ids=lambda c: c["why"])
def test_reductions(case):
    asked = []

    def search(query):
        asked.append(query)
        return [{"name": n, "xrefs": ["CL:1"]} for n in case["index"].get(query, [])]

    got = [
        [query, [term["name"] for term in found]]
        for query, found in om.reductions(case["query"], search)
    ]
    assert got == case["expect"]
    # the same lookups, in the same order, as the R client makes
    assert asked == case["asked"]


@pytest.mark.parametrize("case", FIXTURE["named_by"], ids=lambda c: c["why"])
def test_named_by(case):
    got = om.named_by(case["words"], case["candidates"], case["ontology"])
    assert got == case["expect"]


TERMS = {
    "b cell": ["CL:0000236", "MeSH:D001402"],
    "monocyte": ["CL:0000576"],
    "hspc": ["HGNC:9536"],
    "hematopoietic stem cell": ["CL:0000037"],
    "pdc": ["CL:0000784", "HGNC:8759"],
    # as the graph has it: a synonym of the CD16-negative monocyte, minus lost
    "cd16 monocyte": ["CL:0002057"],
}
SYNONYMS = {
    "cd16 monocyte": [
        {
            "name": "cd14 positive, cd16 negative classical monocyte",
            "xrefs": ["CL:0002057"],
        }
    ],
    "monocyte": [{"name": "mononuclear phagocyte", "xrefs": ["CL:0000576"]}],
}
SEARCH = {
    "cd16 monocyte": [
        {
            "name": "cd14 positive, cd16 negative classical monocyte",
            "xrefs": ["CL:0002057"],
        },
        {"name": "cd16 monocyte", "xrefs": ["CL:0002057"]},
        {"name": "cd16+ monocyte", "xrefs": ["CL:0002397"]},
    ],
    "cd14 monocyte": [{"name": "cd14 positive monocyte", "xrefs": ["CL:0001054"]}],
    "cd14": [{"name": "cd14 positive monocyte", "xrefs": ["CL:0001054"]}],
    "monocyte": [{"name": "monocyte", "xrefs": ["CL:0000576"]}],
    "b cell": [{"name": "b cell", "xrefs": ["CL:0000236"]}],
    "cell intermediate": [
        {"name": "intermediate muscle cell", "xrefs": ["CL:0002216"]}
    ],
    "cell proliferating": [
        {"name": "proliferating natural killer cell", "xrefs": ["CL:4033071"]}
    ],
    "cd4 t cell": [
        {"name": "cd4 cd8 t cell", "xrefs": ["CL:0002489"], "score": 12.4},
        {"name": "cd4 antigen", "xrefs": ["HGNC:1678"], "score": 11.0},
        {
            "name": "cd4 positive, alpha beta t cell",
            "xrefs": ["CL:0000624"],
            "score": 9.0,
        },
    ],
}


def _client():
    sq = SeqoutAPIClient()
    calls = []

    def fake(url, params, response_model):
        calls.append((url.rsplit("/", 1)[-1], dict(params)))
        if url.endswith("/ontology/term"):
            xrefs = TERMS.get(params["term"].lower())
            if xrefs is None:
                response = requests.Response()
                response.status_code = 404
                raise requests.HTTPError(response=response)
            term = params["term"].lower()
            payload = {
                "name": term,
                "xrefs": xrefs,
                "synonyms": SYNONYMS.get(term, []),
            }
        else:
            payload = {"query": params["q"], "terms": SEARCH.get(params["q"], [])}
        return response_model.model_validate(payload)

    sq._sender = fake
    return sq, calls


def _one(label, **kw):
    sq, calls = _client()
    table = sq.match_ontology([label], num_workers=1, **kw)
    return table.iloc[0].to_dict(), calls


@pytest.mark.parametrize(("query", "name", "expected"), FIXTURE["contradicts"])
def test_contradicts(query, name, expected):
    assert om.contradicts(query, name) is expected


def test_a_term_whose_other_name_negates_the_label_is_passed_over():
    row, calls = _one("CD16 Mono", ontology="CL")
    assert (row["id"], row["name"], row["match"]) == (
        "CL:0002397",
        "cd16+ monocyte",
        "fuzzy",
    )
    assert [c[0] for c in calls] == ["term", "term", "search"]
    # a synonym that says nothing about the label's words changes nothing
    row, _ = _one("Monocyte", ontology="CL")
    assert (row["id"], row["match"]) == ("CL:0000576", "exact")


def test_search_sends_the_filter_and_applies_it_too():
    sq, calls = _client()
    hits = sq.search_ontology("cd4 t cell", ontology="CL", limit=7)
    assert calls == [("search", {"q": "cd4 t cell", "limit": 7, "ontology": "CL"})]
    # a server that predates the filter sends the gene back
    assert [h.name for h in hits] == [
        "cd4 cd8 t cell",
        "cd4 positive, alpha beta t cell",
    ]
    assert hits[0].score == pytest.approx(12.4)


def test_search_without_an_ontology_keeps_everything_and_sends_no_filter():
    sq, calls = _client()
    assert len(sq.search_ontology("cd4 t cell")) == len(SEARCH["cd4 t cell"])
    assert calls == [("search", {"q": "cd4 t cell", "limit": 20})]


def test_search_cuts_a_query_the_server_would_refuse():
    sq, calls = _client()
    sq.search_ontology("x" * 500)
    assert len(calls[0][1]["q"]) == 200


def test_a_label_the_graph_knows_as_typed_costs_one_request():
    row, calls = _one("B cell", ontology="CL")
    assert row == {
        "label": "B cell",
        "query": "b cell",
        "id": "CL:0000236",
        "name": "b cell",
        "match": "exact",
        "score": 1.0,
    }
    assert [c[0] for c in calls] == ["term"]


def test_an_abbreviation_is_found_once_rewritten():
    row, calls = _one("Monos", ontology="CL")
    assert (row["id"], row["match"], row["query"]) == (
        "CL:0000576",
        "normalised",
        "monocyte",
    )
    assert [c[1]["term"] for c in calls] == ["Monos", "monocyte"]


def test_a_name_the_graph_knows_only_as_a_gene_is_rewritten_for_the_cell():
    # "hspc" is a heat shock protein to HGNC, but the label means the stem cell
    row, _ = _one("HSPC", ontology="CL")
    assert (row["id"], row["match"]) == ("CL:0000037", "normalised")
    any_source, _ = _one("HSPC")
    assert (any_source["id"], any_source["match"]) == ("HGNC:9536", "exact")


def test_only_the_asked_ontologys_ids_are_reported():
    row, _ = _one("pDC", ontology="CL")
    assert row["id"] == "CL:0000784"
    row, _ = _one("pDC")
    assert row["id"] == "CL:0000784,HGNC:8759"


def test_a_scrambled_label_goes_to_the_name_search():
    row, calls = _one("CD4 T", ontology="CL")
    assert row == {
        "label": "CD4 T",
        "query": "cd4 t cell",
        "id": "CL:0000624",
        "name": "cd4 positive, alpha beta t cell",
        "match": "fuzzy",
        "score": 1.0,
    }
    assert [c[0] for c in calls] == ["term", "term", "search"]
    assert calls[-1][1] == {"q": "cd4 t cell", "limit": 100, "ontology": "CL"}


def test_markers_the_ontology_has_no_term_for_are_set_aside():
    row, calls = _one("CD14+CD163-HLA-DRhi Mono", ontology="CL")
    assert row == {
        "label": "CD14+CD163-HLA-DRhi Mono",
        "query": "cd14 cd163 negative hla drhi monocyte",
        "id": "CL:0001054",
        "name": "cd14 positive monocyte",
        "match": "partial",
        # two of the label's five words are in the term
        "score": 0.4,
    }
    assert [c[0] for c in calls][:3] == ["term", "term", "search"]


def test_of_two_words_that_do_not_go_together_the_lineage_wins():
    # noun-first keeps "intermediate cell", which is no term, lineage-first "b cell"
    row, _ = _one("B intermediate", ontology="CL")
    assert (row["id"], row["name"], row["match"]) == ("CL:0000236", "b cell", "partial")
    assert row["score"] == pytest.approx(0.667)


def test_what_is_left_has_to_be_a_term_word_for_word():
    # "proliferating cell" resembles a term and names none
    row, _ = _one("Plasmablastoid & Proliferating", ontology="CL")
    assert pd.isna(row["id"])
    assert pd.isna(row["match"])


@pytest.mark.parametrize("label", ["Unlabelled", "Doublet", "other", "Low quality"])
def test_a_label_that_is_no_cell_type_stays_unmatched(label):
    row, _ = _one(label, ontology="CL")
    assert pd.isna(row["id"])
    assert pd.isna(row["match"])
    assert pd.isna(row["score"])


def test_reduction_lookups_are_not_repeated_within_a_label():
    _, calls = _one("B intermediate", ontology="CL")
    asked = [c[1]["q"] for c in calls if c[0] == "search"]
    assert len(asked) == len(set(asked))


def test_the_default_refuses_a_name_that_shares_half_its_words():
    # "B_T" is a doublet, not CL:0002038 follicular B helper T cell
    helper = [{"name": "follicular b helper t cell", "xrefs": ["CL:2038"]}]
    extra = {
        "b t cell": helper,
        "b cell t": helper,
        "cell t": [{"name": "t cell", "xrefs": ["CL:0000084"]}],
    }
    SEARCH.update(extra)
    try:
        row, _ = _one("B_T", ontology="CL")
    finally:
        for key in extra:
            del SEARCH[key]
    # both words are known together, so neither is set aside for the other
    assert pd.isna(row["id"])


def test_min_score_decides_how_loose_a_name_match_may_be():
    SEARCH["doublet cell"] = [{"name": "double negative t cell", "xrefs": ["CL:1"]}]
    try:
        strict, _ = _one("Doublet", ontology="CL")
        loose, _ = _one("Doublet", ontology="CL", min_score=0.2)
    finally:
        del SEARCH["doublet cell"]
    assert pd.isna(strict["id"])
    assert pd.isna(strict["match"])
    assert (loose["id"], loose["match"]) == ("CL:1", "fuzzy")


@pytest.mark.parametrize("label", ["7", "12", "?", "+", "3_4"])
def test_a_label_with_no_letters_asks_nothing(label):
    row, calls = _one(label, ontology="CL")
    assert pd.isna(row["id"])
    assert pd.isna(row["match"])
    assert calls == []


def test_labels_are_matched_once_each_in_first_seen_order():
    sq, calls = _client()
    table = sq.match_ontology(
        ["B cell", None, "Monos", " B cell ", float("nan"), "", "Monos", pd.NA],
        ontology="CL",
        num_workers=1,
    )
    assert table["label"].tolist() == ["B cell", "Monos"]
    assert list(table.columns) == ["label", "query", "id", "name", "match", "score"]
    assert sum(c[0] == "term" for c in calls) == 3


def test_no_labels_give_an_empty_table_with_the_same_columns():
    sq, calls = _client()
    table = sq.match_ontology([])
    assert table.empty
    assert list(table.columns) == ["label", "query", "id", "name", "match", "score"]
    assert calls == []


def test_a_pandas_column_is_accepted_as_it_is():
    sq, _ = _client()
    col = pd.Series(["B cell", "B cell", "Monos"], dtype="category")
    assert sq.match_ontology(col, ontology="CL")["id"].tolist() == [
        "CL:0000236",
        "CL:0000576",
    ]


def test_a_server_error_is_not_mistaken_for_an_unknown_label():
    sq = SeqoutAPIClient()

    def fake(url, params, response_model):
        response = requests.Response()
        response.status_code = 500
        raise requests.HTTPError(response=response)

    sq._sender = fake
    with pytest.raises(requests.HTTPError):
        sq.match_ontology(["B cell"])


@pytest.mark.parametrize("method", ["search_ontology", "match_ontology"])
def test_the_parquet_backend_says_it_has_no_graph(method):
    with pytest.raises(SeqoutError, match="ontology graph"):
        getattr(SeqoutParquetClient, method)(None, "x")


@pytest.mark.network
def test_live_labels_reach_the_cell_ontology():
    sq = SeqoutAPIClient()
    table = sq.match_ontology(
        ["CD14 Mono", "CD4 TCM", "B cells", "NK", "Doublet"], ontology="CL"
    ).set_index("label")
    assert table.loc["B cells", "id"] == "CL:0000236"
    assert table.loc["NK", "id"] == "CL:0000623"
    assert table.loc["CD14 Mono", "id"] == "CL:0001054"
    assert table.loc["CD4 TCM", "id"] == "CL:0000904"
    assert pd.isna(table.loc["Doublet", "id"])


@pytest.mark.parametrize(
    ("given", "expected"),
    [("CL", "CL"), ("cl", "CL"), (" Uberon ", "UBERON"), ("mesh", "MeSH"), ("", None)],
)
def test_an_ontology_is_spelled_as_the_server_spells_it(given, expected):
    assert om.check_ontology(given) == expected
    assert om.check_ontology(None) is None


@pytest.mark.parametrize("name", ["NCBITaxon", "CLO", "cell ontology"])
def test_an_ontology_the_graph_lacks_is_refused_before_any_request(name):
    sq, calls = _client()
    with pytest.raises(ValueError, match="not an ontology in the graph"):
        sq.search_ontology("b cell", ontology=name)
    with pytest.raises(ValueError, match="not an ontology in the graph"):
        sq.match_ontology(["b cell"], ontology=name)
    assert calls == []


def test_a_lower_case_ontology_reaches_the_server_in_its_own_spelling():
    sq, calls = _client()
    row = sq.match_ontology(["B cell"], ontology="cl").iloc[0]
    assert row["id"] == "CL:0000236"
    sq.search_ontology("cd4 t cell", ontology="cl")
    assert calls[-1][1]["ontology"] == "CL"


@pytest.mark.parametrize("label", ["x" * 201, "B cell " + "y " * 100])
def test_a_label_longer_than_the_server_takes_is_unmatched_not_an_error(label):
    row, calls = _one(label, ontology="CL")
    assert pd.isna(row["id"])
    assert calls == []


def test_one_overlong_label_does_not_stop_the_others():
    sq, _ = _client()
    table = sq.match_ontology(["z" * 300, "B cell"], ontology="CL", num_workers=1)
    assert table["id"].isna().tolist() == [True, False]


@pytest.mark.parametrize(
    ("label", "query"),
    [("\u03b3\u03b4 T", "gamma delta t cell"), ("na\u00efve B", "naive b cell")],
)
def test_letters_outside_ascii_are_spelled_out_not_dropped(label, query):
    # if dropped, "\u03b3\u03b4 T" is an exact match for the plain T cell
    row, calls = _one(label, ontology="CL")
    assert row["query"] == query
    assert calls[1][1]["term"] == query


@pytest.mark.parametrize("label", ["cells", "Cell", "\uff34 cells"])
def test_a_label_that_says_only_cell_asks_nothing(label):
    row, calls = _one(label, ontology="CL")
    assert pd.isna(row["id"])
    assert calls == []


@pytest.mark.parametrize(
    ("label", "kept"),
    [
        ("CD4 Mono", "monocyte"),
        ("CD8 DC", "dendritic"),
        ("CD4 Macrophage", "macrophage"),
    ],
)
def test_a_cd4_or_cd8_label_naming_another_cell_is_not_made_a_t_cell(label, kept):
    query = om.normalise(label)
    assert kept in query.split()
    assert "t" not in query.split()
