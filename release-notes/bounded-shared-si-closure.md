# Bound Shared SI descendant work before data-element joins

## Changes for users

Descendant-expanded data-element lookup counts the distinct NCIt closure, including its
start, before joining caDSR data. Above 1,000 concepts it returns bound_exceeded with
closure_concepts, limit and reached, not partial joined content. Exact-code queries do not
perform that check. The existing single-read workflow composition is protected by exact
fixture request counts; no process-wide response cache was introduced.

## Upgrade

No configuration change or new caller parameter. For an oversized closure, choose a narrower
concept or call without expandDescendants. Existing result-page and association caps remain
independent. The bound and its reason are published in the tool description and limits guide.

## Security

No security fixes in this release. Existing permissions, graph-release checks, deadlines,
origin binding and upstream error handling remain unchanged.
