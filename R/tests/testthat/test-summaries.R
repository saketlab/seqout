test_that("summaries names the accessions that came back with no record", {
  local_mocked_bindings(
    .prj_study = function(con, accession) accession,
    .api_post = function(con, path, body, ...) list(list(accession = "GSE168652", title = "t")),
    .package = "seqout"
  )

  expect_warning(
    out <- summaries(c("GSE168652", "GSM1", "SRR1"), con = fake_con(backend = "api")),
    "GSM1"
  )
  expect_equal(nrow(out), 1)
})

test_that("summaries asks for the study a BioProject stands for", {
  posted <- NULL
  local_mocked_bindings(
    .prj_study = function(con, accession) {
      if (grepl("^PRJ", accession)) "CRA027437" else accession
    },
    .api_post = function(con, path, body, ...) {
      posted <<- body$accessions
      list(list(accession = "CRA027437"))
    },
    .package = "seqout"
  )

  expect_silent(summaries("PRJCA042384", con = fake_con(backend = "api")))
  expect_equal(posted, list("CRA027437"))
})

test_that("summaries reads the dump when the connection is Parquet", {
  asked <- NULL
  local_mocked_bindings(
    .prj_study = function(con, accession) accession,
    .api_post = function(...) stop("must not reach the API"),
    .summaries_from_db = function(con, accessions) {
      asked <<- accessions
      tibble::tibble(accession = "GSE168652", title = "t", description = "d")
    },
    .package = "seqout"
  )

  expect_silent(summaries("GSE168652", con = fake_con()))
  expect_equal(asked, "GSE168652")
})

test_that("summaries does not call records missing when the API gave no answer", {
  local_mocked_bindings(
    .prj_study = function(con, accession) accession,
    .api_post = function(con, path, body, ...) NULL,
    .package = "seqout"
  )
  expect_no_warning(out <- summaries(c("GSE1", "GSE2"), con = fake_con(backend = "api")))
  expect_equal(nrow(out), 0)
})

test_that("the missing-record warning agrees with the count it names", {
  local_mocked_bindings(
    .prj_study = function(con, accession) accession,
    .api_post = function(con, path, body, ...) list(list(accession = "GSE1"), list(accession = "GSE2")),
    .package = "seqout"
  )
  expect_warning(
    summaries(c("GSE1", "GSE2", "GSM1"), con = fake_con(backend = "api")),
    "1 of 3 accessions has no project record"
  )
})

test_that("the dump reports a run as missing, as the API does, and does not stop", {
  asked <- NULL
  local_mocked_bindings(
    .db_query = function(con, sql, params = NULL) {
      asked <<- params
      tibble::tibble(accession = "GSE168652", title = "t", description = "d")
    },
    .package = "seqout"
  )
  expect_warning(out <- summaries(c("GSE168652", "SRR123"), con = fake_con()), "SRR123")
  expect_equal(out$accession, "GSE168652")
  expect_equal(asked, list("GSE168652"))
})
