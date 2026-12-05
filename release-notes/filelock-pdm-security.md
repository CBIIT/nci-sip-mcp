# Update filelock and the PDM bootstrap security stack

## Changes for users

Pin filelock 4.3.2 in the project and server-image lock. The separate CI bootstrap now
uses PDM 2.29.8 with the compatible Hishel 2 and unearth 0.19 stack. Audit recognises
PDM's current acceptance editable line exactly; unrecognised requirements still fail.

## Upgrade

No server-argument or index migration is required. Contributors using the documented
Linux PDM setup should use the updated QUICKSTART command. The four CI tool roots and
their complete wheel-hashed closure remain pinned separately from the project lock.

## Security

Filelock 4.3.2 addresses local lock-exclusion and availability advisories, including CVE-2026-144405 in the Hugging Face download-cache lock when another local account can plant and remove files in a shared sticky lock directory. PDM 2.29.8 addresses CVE-2026-141547, startup plugin-code execution from a crafted untrusted checkout matching its prepared path and Python layout when PDM_CACHE_DIR is unset. PDM and the bootstrap's filelock package are build/CI tooling; PDM is not shipped in the server image. No exploitation here is claimed.
