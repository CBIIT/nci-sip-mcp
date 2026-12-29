# Install the index package from PyPI

## Changes for users

The terminology index package now comes from PyPI as an exact version. This change of the source needs no step of its own.

What operators can notice:

- An installation no longer builds the index package from its Git repository. The installer takes it from its hash list, like every other package.
- An offline installation set holds the lists `base.txt`, `server.txt` and `indexed.txt`. The file `terminology-index.txt` is gone.

## Upgrade

The change of the package source needs no extra step. The new engine needs a new index: follow the upgrade steps of the note on the index engine 1.0. To prepare an offline set of an earlier version, use the scripts of that version.

## Security

No security fixes in this release.
