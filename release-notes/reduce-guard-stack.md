# Smaller explicit diagnostic request guards

Simplify explicit diagnostic request guards while preserving native transport, authorization,
release binding and completion accounting.

## Changes for users

- Retire legacy child registration, direct lease-entry declarations and HTTP observer callbacks.
  Explicit callers retain child custody; native completion owners and transport-entry receipts remain.
## Upgrade

New diagnostic summaries use strict schema v2 without the unmeasured denials placeholder;
private ledgers use SQLite user_version 2. Start a fresh run rather than attaching to older
private evidence. Incompatible summaries/ledgers are rejected, never rewritten.

## Security

Ledger keys and HMACs are removed under the owner's O7 decision. Private SHA256 digests
retain complete canonical binding checks for accidental mismatches, not keyed authenticity.
Native/default-deny behavior, authorization/origin/supervision/release binding, and uncertain
receipt capacity remain unchanged.
