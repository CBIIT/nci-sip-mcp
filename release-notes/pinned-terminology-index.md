# Use the pinned terminology index and fix index recovery

## Changes for users

The NCIt index now uses the installed terminology index package instead of the bundled engine. Search results for valid inputs and the MCP tool schemas are unchanged.

- D1: Opening a schema-5 index with mismatched field-vector widths now stops migration and leaves the original data intact rather than silently repartitioning the vectors.
- D2: Direct Python engine calls reject invalid page limits, offsets and modes before ranking. MCP and CLI search validation is unchanged.
- D3: Custom Python embedding providers can return standard-library `array.array` rows. The engine stores them as little-endian float32 rather than failing with `AttributeError`. The built-in providers are unchanged.
- D4: An unfinished sample build no longer appears in `index-builds` or accepts `index-activate`. Attempting to activate it while the sample is being written no longer leaves the index without an active build.
- D5: `index-rebuild` now reads multi-line records in migrated schema-4 and schema-5 snapshots without failing to decode their JSON.
- D6: If activations overlap sample indexing, sample cleanup no longer deletes the completed predecessor needed for rollback.

## Upgrade

This is the first MCP release with a Git-pinned base dependency. For an offline install or upgrade from wheels, stage both the MCP wheel and the terminology index wheel. Verify the terminology wheel's SHA-256 against the `terminology-index.toml` record packaged in the MCP wheel, then use the [offline install procedure](https://github.com/CBIIT/nci-sip-mcp/blob/4f14cc94/docs/container.md#offline-install-and-rollback). An MCP wheel by itself is not enough for a fresh offline install.

Keep a backup before opening a legacy index. If migration reports a schema-5 width mismatch, keep the original snapshot and rebuild from a known-good source in a separate data directory rather than forcing migration of the malformed vectors.

## Security

No security fixes in this release.
