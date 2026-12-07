# Recorder mutation assurance and isolated validation children

## Changes for users

No server-tool behavior change. Offline recorder tests now distinguish safety refusals,
complete allowed captures, local derivations and publication states. The fixture corpus
and expected MCP acceptance outcomes are unchanged; no live recording was performed.

## Upgrade

No operator configuration change. Mutation-runner child pytest invocations use their
own temporary roots, preventing concurrent cleanup of a shared pytest-current directory.
Eager-import mutation fingerprints retain Python 3.14 identity on Python 3.15; nondefault
lazy imports remain distinct. Seven measured recorder equivalents carry scoped reasons
and reconsideration conditions; NO_TESTS results are never exempted.

## Security

No security fix or transport-grant change. Tests protect existing path, header, budget,
release-pin, complete-body and publication checks without contacting upstream services.
