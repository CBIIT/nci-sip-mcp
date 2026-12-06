# Refuse caDSR paging when the list changes

## Changes for users

caDSR search, context-list and CRDC code-map cursors now bind item identities and order.
If the applied list changes between pages, the call returns invalid_request and asks the
caller to restart, rather than silently skipping or repeating an item. Text edits keep their
current content and each page's provenance.

## Upgrade

Discard caDSR list cursors issued before this change and restart the list without a cursor.
EVS and indexed-search cursors are unchanged. Numeric item-version spellings remain preserved.

## Security

No security fixes in this release. Cursor fingerprints guard list consistency; they are
not authentication or full-content snapshots.
