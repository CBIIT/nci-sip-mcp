# The full NCIt index is built from a named release archive

## Changes for users

`index-build` now needs `--release`, such as `--release 26.12d`. It downloads the stated OWL
archive of that release, `archive/<release>_Release/Thesaurus.OWL.zip`, from the EVS file server
and makes no EVS REST request. It never follows the alias of the latest release. A name the server
does not have is `not_found`, and a file that declares another release is `release_mismatch`.
`--sha256`, in lowercase hexadecimal, checks the archive's digest; a different digest is `invalid_request`. In each of these
cases nothing is imported and the working index keeps serving. The build is not activated.

The archive, its member `Thesaurus.owl` and the archive's SHA-256 are in the `index-build`
result (its `manifest.provenance`) and in the provenance of every concept of the build. Each concept carries what the file
states and nothing else; for example it has no `leaf`. `active` is false exactly when one of its
statuses is `Retired_Concept`. A concept with two or more statuses has no `status`; the new field
`statuses` then lists them all in file order. Concepts with one status are shown as before.

The report of `index-build` no longer has `nullLists`, which counted EVS REST lists. It has
`deprecatedWithoutRetiredStatus`: how many concepts the file marks deprecated that stay active.

## Upgrade

Add `--release` to every `index-build` call. In fixture mode, set `NCI_SIP_EVS_FTP_URL` to the
file server or a mirror before you run `index-build`; live mode defaults to
`https://evs.nci.nih.gov/ftp1/NCI_Thesaurus`. Existing builds are served as before.

## Security

The archive is accepted only as a ZIP whose only member is `Thesaurus.owl`, within 256 MiB for the archive and
3 GiB for the member, with a CRC that holds to the end. A member that declares a document type is
refused before it is parsed, so it can neither expand entities nor reach another resource.
