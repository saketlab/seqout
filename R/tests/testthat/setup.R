# An aria2c or axel on the developer's PATH stays out of the mocked downloads.
withr::local_envvar(SEQOUT_DOWNLOADER = "builtin", SEQOUT_INSTALL_ARIA2C = "", .local_envir = testthat::teardown_env())
