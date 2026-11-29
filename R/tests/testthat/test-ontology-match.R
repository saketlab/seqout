# cases shared with python/tests/test_ontology_match.py

onto_cases <- jsonlite::read_json(test_path("fixtures", "ontology-labels.json"))

test_that("labels are rewritten towards the ontology's wording", {
  for (case in onto_cases$normalise) {
    expect_equal(seqout:::.onto_normalise(case[[1]]), case[[2]], info = case[[1]])
  }
})

test_that("every abbreviation has a shared case", {
  covered <- tolower(vapply(onto_cases$normalise, function(c) c[[1]], character(1)))
  expect_setequal(intersect(names(seqout:::.onto_abbreviations), covered), names(seqout:::.onto_abbreviations))
})

test_that("normalising twice changes nothing more", {
  for (case in onto_cases$normalise) {
    expect_equal(seqout:::.onto_normalise(case[[2]]), case[[2]], info = case[[2]])
  }
})

test_that("similarity is the shared share of words, whichever side is the label", {
  for (case in onto_cases$similarity) {
    expect_equal(seqout:::.onto_similarity(case[[1]], case[[2]]), case[[3]], info = case[[1]])
    expect_equal(seqout:::.onto_similarity(case[[2]], case[[1]]), case[[3]], info = case[[1]])
  }
})

test_that("the best candidate is the one that reads most like the query", {
  for (case in onto_cases$best) {
    got <- seqout:::.onto_best(case$query, case$candidates, case$ontology, case$min_score)
    want <- case$expect
    if (is.null(want)) {
      expect_null(got, info = case$why)
    } else {
      expect_equal(got, list(name = want$name, id = want$id, score = want$score), info = case$why)
    }
  }
})

test_that("words no term holds are set aside, from both ends", {
  for (case in onto_cases$reductions) {
    asked <- character(0)
    search <- function(query) {
      asked <<- c(asked, query)
      lapply(case$index[[query]] %||% list(), function(n) list(name = n, xrefs = list("CL:1")))
    }
    got <- lapply(seqout:::.onto_reductions(case$query, search), function(r) {
      list(r$query, lapply(r$found, function(t) t$name))
    })
    expect_equal(got, case$expect, info = case$why)
    # the same lookups, in the same order, as the Python client makes
    expect_equal(asked, as.character(unlist(case$asked)), info = case$why)
  }
})

test_that("a reduced query is matched only by a term of the same words", {
  for (case in onto_cases$named_by) {
    got <- seqout:::.onto_named_by(case$words, case$candidates, case$ontology)
    want <- case$expect
    if (is.null(want)) {
      expect_null(got, info = case$why)
    } else {
      expect_equal(got, list(name = want$name, id = want$id), info = case$why)
    }
  }
})

onto_terms <- list(
  "b cell" = list("CL:0000236", "MeSH:D001402"),
  "monocyte" = list("CL:0000576"),
  "hspc" = list("HGNC:9536"),
  "hematopoietic stem cell" = list("CL:0000037"),
  "pdc" = list("CL:0000784", "HGNC:8759"),
  # as the graph has it: a synonym of the CD16-negative monocyte, minus lost
  "cd16 monocyte" = list("CL:0002057")
)
onto_synonyms <- list(
  "cd16 monocyte" = list(list(name = "cd14 positive, cd16 negative classical monocyte", xrefs = list("CL:0002057"))),
  "monocyte" = list(list(name = "mononuclear phagocyte", xrefs = list("CL:0000576")))
)
onto_search <- list(
  "cd16 monocyte" = list(
    list(name = "cd14 positive, cd16 negative classical monocyte", xrefs = list("CL:0002057")),
    list(name = "cd16 monocyte", xrefs = list("CL:0002057")),
    list(name = "cd16+ monocyte", xrefs = list("CL:0002397"))
  ),
  "cd14 monocyte" = list(list(name = "cd14 positive monocyte", xrefs = list("CL:0001054"))),
  "cd14" = list(list(name = "cd14 positive monocyte", xrefs = list("CL:0001054"))),
  "monocyte" = list(list(name = "monocyte", xrefs = list("CL:0000576"))),
  "b cell" = list(list(name = "b cell", xrefs = list("CL:0000236"))),
  "cell intermediate" = list(list(name = "intermediate muscle cell", xrefs = list("CL:0002216"))),
  "cell proliferating" = list(list(name = "proliferating natural killer cell", xrefs = list("CL:4033071"))),
  "cd4 t cell" = list(
    list(name = "cd4 cd8 t cell", xrefs = list("CL:0002489"), score = 12.4),
    list(name = "cd4 antigen", xrefs = list("HGNC:1678"), score = 11),
    list(name = "cd4 positive, alpha beta t cell", xrefs = list("CL:0000624"), score = 9)
  )
)

mock_graph <- function(search = onto_search, .env = parent.frame()) {
  log <- new.env(parent = emptyenv())
  log$calls <- list()
  local_mocked_bindings(
    .api_get = function(con, path, ..., null_on = integer(0), .accepts = NULL) {
      params <- list(...)
      log$calls[[length(log$calls) + 1L]] <- c(list(path = path), params)
      if (path == "/ontology/term") {
        xrefs <- onto_terms[[tolower(params$term)]]
        if (is.null(xrefs)) {
          return(NULL)
        }
        term <- tolower(params$term)
        return(list(name = term, xrefs = xrefs, synonyms = onto_synonyms[[term]] %||% list()))
      }
      list(query = params$q, terms = search[[params$q]] %||% list())
    },
    .env = .env
  )
  log
}
paths <- function(log) vapply(log$calls, function(c) basename(c$path), character(1))

test_that("a name that negates a marker the query names is a contradiction", {
  for (case in onto_cases$contradicts) {
    expect_equal(seqout:::.onto_contradicts(case[[1]], case[[2]]), case[[3]], info = paste(case[[1]], case[[2]], sep = " | "))
  }
})

test_that("a term whose other name negates the label is passed over", {
  log <- mock_graph()
  row <- ontology_match("CD16 Mono", ontology = "CL", con = rest_con())
  expect_equal(c(row$id, row$name, row$match), c("CL:0002397", "cd16+ monocyte", "fuzzy"))
  expect_equal(paths(log), c("term", "term", "search"))
  # a synonym that says nothing about the label's words changes nothing
  row <- ontology_match("Monocyte", ontology = "CL", con = rest_con())
  expect_equal(c(row$id, row$match), c("CL:0000576", "exact"))
})

test_that("search sends the filter and applies it too", {
  log <- mock_graph()
  hits <- ontology_search("cd4 t cell", ontology = "CL", limit = 7, con = rest_con())
  expect_equal(log$calls[[1]][c("q", "limit", "ontology")], list(q = "cd4 t cell", limit = 7, ontology = "CL"))
  # a server that predates the filter sends the gene back
  expect_equal(hits$name, c("cd4 cd8 t cell", "cd4 positive, alpha beta t cell"))
  expect_equal(hits$score, c(12.4, 9))
  expect_type(hits$xrefs, "list")
  expect_equal(names(hits), c("name", "xrefs", "has_children", "score"))
})

test_that("search without an ontology keeps everything", {
  mock_graph()
  expect_equal(nrow(ontology_search("cd4 t cell", con = rest_con())), 3L)
  empty <- ontology_search("nothing like it", con = rest_con())
  expect_equal(nrow(empty), 0L)
  expect_equal(names(empty), c("name", "xrefs", "has_children", "score"))
})

test_that("search cuts a query the server would refuse", {
  log <- mock_graph()
  ontology_search(strrep("x", 500), con = rest_con())
  expect_equal(nchar(log$calls[[1]]$q), 200L)
})

test_that("a label the graph knows as typed costs one request", {
  log <- mock_graph()
  out <- ontology_match("B cell", ontology = "CL", con = rest_con())
  expect_equal(
    as.list(out),
    list(label = "B cell", query = "b cell", id = "CL:0000236", name = "b cell", match = "exact", score = 1)
  )
  expect_equal(paths(log), "term")
})

test_that("an abbreviation is found once rewritten", {
  log <- mock_graph()
  out <- ontology_match("Monos", ontology = "CL", con = rest_con())
  expect_equal(c(out$id, out$match, out$query), c("CL:0000576", "normalised", "monocyte"))
  expect_equal(vapply(log$calls, function(c) c$term, ""), c("Monos", "monocyte"))
})

test_that("a name the graph knows only as a gene is rewritten for the cell", {
  # "hspc" is a heat shock protein to HGNC, but the label means the stem cell
  mock_graph()
  out <- ontology_match("HSPC", ontology = "CL", con = rest_con())
  expect_equal(c(out$id, out$match), c("CL:0000037", "normalised"))
  any_source <- ontology_match("HSPC", con = rest_con())
  expect_equal(c(any_source$id, any_source$match), c("HGNC:9536", "exact"))
})

test_that("only the asked ontology's ids are reported", {
  mock_graph()
  expect_equal(ontology_match("pDC", ontology = "CL", con = rest_con())$id, "CL:0000784")
  expect_equal(ontology_match("pDC", con = rest_con())$id, "CL:0000784,HGNC:8759")
})

test_that("a scrambled label goes to the name search", {
  log <- mock_graph()
  out <- ontology_match("CD4 T", ontology = "CL", con = rest_con())
  expect_equal(
    as.list(out),
    list(
      label = "CD4 T", query = "cd4 t cell", id = "CL:0000624",
      name = "cd4 positive, alpha beta t cell", match = "fuzzy", score = 1
    )
  )
  expect_equal(paths(log), c("term", "term", "search"))
  expect_equal(log$calls[[3]][c("q", "limit", "ontology")], list(q = "cd4 t cell", limit = 100, ontology = "CL"))
})

test_that("markers the ontology has no term for are set aside", {
  log <- mock_graph()
  out <- ontology_match("CD14+CD163-HLA-DRhi Mono", ontology = "CL", con = rest_con())
  expect_equal(
    as.list(out),
    list(
      label = "CD14+CD163-HLA-DRhi Mono", query = "cd14 cd163 negative hla drhi monocyte",
      id = "CL:0001054", name = "cd14 positive monocyte", match = "partial",
      # two of the label's five words are in the term
      score = 0.4
    )
  )
  expect_equal(paths(log)[1:3], c("term", "term", "search"))
})

test_that("of two words that do not go together the lineage wins", {
  # noun-first keeps "intermediate cell", which is no term, lineage-first "b cell"
  log <- mock_graph()
  out <- ontology_match("B intermediate", ontology = "CL", con = rest_con())
  expect_equal(c(out$id, out$name, out$match), c("CL:0000236", "b cell", "partial"))
  expect_equal(out$score, 0.667)
  asked <- unlist(lapply(log$calls, function(c) c$q))
  expect_equal(anyDuplicated(asked), 0L)
})

test_that("what is left has to be a term word for word", {
  # "proliferating cell" resembles a term and names none
  mock_graph()
  out <- ontology_match("Plasmablastoid & Proliferating", ontology = "CL", con = rest_con())
  expect_true(is.na(out$id) && is.na(out$match))
})

test_that("a label that is no cell type stays unmatched", {
  mock_graph()
  out <- ontology_match(c("Unlabelled", "Doublet", "other", "Low quality"), ontology = "CL", con = rest_con())
  expect_true(all(is.na(out$id)) && all(is.na(out$match)) && all(is.na(out$score)))
})

test_that("the default refuses a name that shares half its words", {
  # "B_T" is a doublet, not CL:0002038 follicular B helper T cell
  helper <- list(list(name = "follicular b helper t cell", xrefs = list("CL:2038")))
  mock_graph(c(onto_search, list(
    "b t cell" = helper, "b cell t" = helper,
    "cell t" = list(list(name = "t cell", xrefs = list("CL:0000084")))
  )))
  # both words are known together, so neither is set aside for the other
  expect_true(is.na(ontology_match("B_T", ontology = "CL", con = rest_con())$id))
})

test_that("min_score decides how loose a name match may be", {
  search <- list("doublet cell" = list(list(name = "double negative t cell", xrefs = list("CL:1"))))
  mock_graph(search)
  strict <- ontology_match("Doublet", ontology = "CL", con = rest_con())
  expect_true(is.na(strict$id) && is.na(strict$match) && is.na(strict$score))
  loose <- ontology_match("Doublet", ontology = "CL", min_score = 0.2, con = rest_con())
  expect_equal(c(loose$id, loose$match), c("CL:1", "fuzzy"))
})

test_that("a label with no letters asks nothing", {
  log <- mock_graph()
  out <- ontology_match(c("7", "12", "?", "+", "3_4"), ontology = "CL", con = rest_con())
  expect_true(all(is.na(out$id)) && all(is.na(out$match)))
  expect_length(log$calls, 0L)
})

test_that("labels are matched once each, in first-seen order", {
  log <- mock_graph()
  out <- ontology_match(
    c("B cell", NA, "Monos", " B cell ", "", "Monos"),
    ontology = "CL", con = rest_con()
  )
  expect_equal(out$label, c("B cell", "Monos"))
  expect_equal(names(out), c("label", "query", "id", "name", "match", "score"))
  expect_equal(sum(paths(log) == "term"), 3L)
})

test_that("no labels give an empty table with the same columns", {
  log <- mock_graph()
  out <- ontology_match(character(0), con = rest_con())
  expect_equal(nrow(out), 0L)
  expect_equal(names(out), c("label", "query", "id", "name", "match", "score"))
  expect_length(log$calls, 0L)
})

test_that("a factor column is accepted as it is", {
  mock_graph()
  out <- ontology_match(factor(c("B cell", "B cell", "Monos")), ontology = "CL", con = rest_con())
  expect_equal(out$id, c("CL:0000236", "CL:0000576"))
})

test_that("the matchers refuse a Parquet connection", {
  expect_error(ontology_search("x", con = fake_con()), "reads the REST API")
  expect_error(ontology_match("x", con = fake_con()), "reads the REST API")
})

test_that("the PascalCase names are the same functions", {
  expect_identical(OntologyMatch, ontology_match)
  expect_identical(OntologySearch, ontology_search)
})

test_that("live labels reach the Cell Ontology", {
  skip_if_offline()
  skip_on_cran()
  out <- ontology_match(c("CD14 Mono", "CD4 TCM", "B cells", "NK", "Doublet"), ontology = "CL")
  expect_equal(out$id[1:4], c("CL:0001054", "CL:0000904", "CL:0000236", "CL:0000623"))
  expect_true(is.na(out$id[5]))
})

test_that("an ontology is spelled as the server spells it, and one it lacks is refused", {
  log <- mock_graph()
  out <- ontology_match("B cell", ontology = "cl", con = rest_con())
  expect_equal(out$id, "CL:0000236")
  ontology_search("cd4 t cell", ontology = "cl", con = rest_con())
  expect_equal(log$calls[[length(log$calls)]]$ontology, "CL")
  # an empty name is no filter, as in the Python client
  expect_equal(nrow(ontology_search("cd4 t cell", ontology = "", con = rest_con())), 3L)
  n <- length(log$calls)
  for (name in c("NCBITaxon", "CLO", "cell ontology")) {
    expect_error(ontology_search("b cell", ontology = name, con = rest_con()), "not an ontology")
    expect_error(ontology_match("b cell", ontology = name, con = rest_con()), "not an ontology")
  }
  expect_length(log$calls, n)
})

test_that("a label longer than the server takes is unmatched, not an error", {
  log <- mock_graph()
  long <- c(strrep("x", 201), paste0("B cell ", strrep("y ", 100)))
  out <- ontology_match(c(long, "B cell"), ontology = "CL", con = rest_con())
  expect_equal(is.na(out$id), c(TRUE, TRUE, FALSE))
  expect_equal(paths(log), "term")
})

test_that("letters outside ASCII are spelled out, not dropped", {
  # if dropped, a gamma-delta T label is an exact match for the plain T cell
  log <- mock_graph()
  out <- ontology_match(c("γδ T", "naïve B"), ontology = "CL", con = rest_con())
  expect_equal(out$query, c("gamma delta t cell", "naive b cell"))
  expect_true("gamma delta t cell" %in% unlist(lapply(log$calls, function(c) c$term)))
})

test_that("a label that says only cell asks nothing", {
  log <- mock_graph()
  out <- ontology_match(c("cells", "Cell", "Ｔ cells"), ontology = "CL", con = rest_con())
  expect_true(all(is.na(out$id)))
  expect_length(log$calls, 0L)
})

test_that("a no-break space around a label is trimmed, as Python's strip() does", {
  mock_graph()
  out <- ontology_match(c("B cell ", "B cell"), ontology = "CL", con = rest_con())
  expect_equal(out$label, "B cell")
})

test_that("a CD4 or CD8 label naming another cell is not made a T cell", {
  for (label in c("CD4 Mono", "CD8 DC", "CD4 Macrophage")) {
    expect_false("t" %in% strsplit(seqout:::.onto_normalise(label), " ")[[1]], info = label)
  }
})
