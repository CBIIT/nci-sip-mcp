# Preserve upstream requests and relation details

## Changes for users
HTTPS requests retried through a proxy now keep their original request path. Relationship walks retain distinct relationships when their qualifiers or evidence differ. Upstream JSON numbers that overflow to a non-finite value are reported as an upstream error. The CRDC model-alignment prompt compares EVS and Shared Semantic Infrastructure (Shared SI) NCIt releases and labels graph data with its reported release when they differ.

## Upgrade
No action required.

## Security
No security fixes in this release.
