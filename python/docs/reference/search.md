---
description: SearchParams, StructuredSearchParams, SearchResults and the plan that routes a search.
---

# Search

[`plan_search`][seqout.search_plan.plan_search] selects the endpoint from the
filters and names the filters and the sort that the client must apply locally.
See [Search](../library.md#search-for-studies) for filters and examples.

Both parameter models reject undeclared fields, so a typo cannot become an
unfiltered search.

::: seqout.models.api_models.SearchParams

::: seqout.models.api_models.StructuredSearchParams

::: seqout.search_plan.plan_search

::: seqout.search_plan.apply_plan

::: seqout.search_plan.SearchPlan

::: seqout.search_plan.is_boolean_query

::: seqout.models.cohort_models.CohortSample

::: seqout.models.cohort_models.Cohort

::: seqout.models.cohort_models.SingleCellSample

::: seqout.models.cohort_models.SingleCellSamples

::: seqout.models.cohort_models.MicrobeOrganism

::: seqout.models.cohort_models.Microbes

::: seqout.cohort.microbe_detections

::: seqout.models.search_models.SearchFacetCounts

::: seqout.models.search_models.SearchSuggestions

::: seqout.models.search_models.SearchInvestigator

::: seqout.models.search_models.SearchInvestigators

::: seqout.models.search_models.EnrichedColumn

::: seqout.models.search_models.EnrichedColumns

::: seqout.models.search_models.FilterValues

::: seqout.models.pentimento_models.SingleCellStatus

::: seqout.models.pentimento_models.SingleCellStudySummary

::: seqout.models.pentimento_models.SingleCellCorpusStudy

::: seqout.models.pentimento_models.TissueMicrobeRate

::: seqout.models.pentimento_models.TissueMicrobeRates

::: seqout.models.api_models.OntologyTerm

::: seqout.models.api_models.OntologyName

::: seqout.models.api_models.SearchResults

::: seqout.models.models.BaseContainer
