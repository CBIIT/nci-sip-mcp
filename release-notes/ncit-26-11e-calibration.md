# Bind the full-index calibration to NCIt 26.11e

## Changes for users

The shipped SapBERT retrieval calibration now covers the measured full NCIt 26.11e corpus:
213,992 concepts and 931,725 fields. Its twelve engineering judgments, measured aggregate
scores and first-expected ranks match the retained 26.09d evidence. The agreed margins
produce unchanged numerical floors; the release binding and evaluation-set version are new.
This is engineering regression evidence, not NCI SME or clinical validation.

## Upgrade

Full-index operators selecting 26.11e can build and evaluate under the matching shipped
calibration before activating their candidate. Existing evaluated snapshots retain rollback
behavior; do not apply the new release binding to an old candidate, and use the retained
26.09d set explicitly when reproducing its old evaluation.

## Security

No security fixes in this release. Authorization, credentials and release/model compatibility
checks are unchanged. No activation or deployment is performed by this calibration update.
