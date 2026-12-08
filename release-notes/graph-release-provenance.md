# Report the Shared SI graph's own NCIt release

## Changes for users

An explicit `release` now has to match the Shared SI NCIt graph for exact-code reads as well
as descendant expansion. A difference returns `release_mismatch`; a missing graph version
returns `release_not_available`, before graph content rows are read.

Without `release` or expansion, `find_data_elements_for_concept` reports only the graph's
NCIt version and date, or omits `provenance.release` when the version is absent. It does not
discover an EVS release or establish, use as its release or change an EVS session pin.
`ground_value` applies that rule to its graph hops and result-level graph provenance while
keeping normal EVS selection for its concept. Both actual graph identities remain present.

## Upgrade

Allow `provenance.release` to be absent on graph-derived data-element uses, permissible-value
uses, empty graph results and the result-level `ground_value` envelope. When present it may
name the graph's version and date rather than EVS's selected version and date. Do not copy
the EVS concept release into graph provenance or treat matching NCIt versions as evidence
of caDSR graph freshness. EVS concept provenance still requires its release.

Omit `release` for independent exact graph reads. If you send it explicitly, handle graph
`release_mismatch` and `release_not_available`; expansion still requires alignment. Restart
exact graph pagination after upgrading because continuations bind the revised arguments.
Unpinned graph calls retain zero/private cache hints.

## Security

No security fixes in this release.
