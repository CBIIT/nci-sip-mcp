# Search EVS by exact property values and NCIt subsets

## Changes for users

`search_concepts` now accepts scalar `property`, `propertyValue` and `subset` selectors in
lexical/typeahead modes. A complete property pair permits query omission; a subset is one
NCIt code or `*`, meaning membership of at least one subset. Every property-filtered call
reads EVS's own catalogue for the pinned release and checks the code/name case-sensitively,
without caching it. Unknown properties fail with `invalid_request`; a known property with
no matching value is a genuine empty result. The extra request is counted and audited.

**Deliberate visible change:** filtered and unfiltered lexical/typeahead hits and empty pages
now report the actual search-page URL, with all parameters, in `provenance.sourceUri`, not
the concept address. Other tools' URIs and the provenance record's shape are unchanged.

## Upgrade

Selectors are scalars, not lists, and each is bounded to 1,000 code points without shortening.
Property/value text is preserved. Cursors bind the exact filters; Unicode encoding keeps v1
and the existing ceiling while older escaped tokens remain readable.

Filters with semantic/hybrid are invalid requests. The message names both alternatives:
lexical/typeahead for word filtering, or an unfiltered meaning search followed by subset
membership selection with `get_concept_subsets` or `expand_value_set`. Subset alone names
`expand_value_set` for listing members; subset on non-NCIt is refused before network work.

Property alone, the mapset list, REST paged subset members and full concept history are named
not offered. Existing FHIR expansion and unfiltered indexed search remain available. No new
setting or index migration is required. Owner re-evaluation of semantic subset composition
is separate from this increment; no full-index build or live schedule is enabled here.

## Security

No security fixes in this release. New filter arguments are hashed in the existing audit.
