"""The stated NCIt OWL archive of one named release, read from the EVS file server.

The archive is the release as EVS publishes it. Each concept becomes a record of its own form:
what the file states, under the names below, and nothing the file does not state. The only
derived value is `active`, by the owner's rule (#1475): false exactly when a `P310` value is
`Retired_Concept`.
"""

from __future__ import annotations

import errno
import re
import zipfile
import zlib
from collections.abc import Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from tempfile import TemporaryFile
from typing import IO, Literal
from xml.etree import ElementTree

from .errors import PlatformError, index_storage_error
from .http_client import HttpClient
from .validation import NCIT_CODE_FORM

ARCHIVE_NAME = "Thesaurus.OWL.zip"
MEMBER_NAME = "Thesaurus.owl"
# The 26.09d archive is 45,866,376 bytes and 26.11e and 26.12d are about 46 MB. Four times that
# leaves room to grow; remeasure when a release archive passes 128 MB.
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
# The 26.09d member is 753,577,794 bytes. The bound stops a compressed file that expands without
# limit; remeasure when a release member passes 1.5 GB.
MAX_MEMBER_BYTES = 3 * 1024**3
RETIRED_STATUS = "Retired_Concept"

_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
_OWL = "{http://www.w3.org/2002/07/owl#}"
_NCIT = "{http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#}"
_NCIT_ONTOLOGY = "http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl"
_DC = "{http://purl.org/dc/elements/1.1/}"
_ZIP_TYPES = frozenset({"application/zip", "application/x-zip-compressed"})
_SUPPORTED_COMPRESSION = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_XSD_BOOLEAN_DATATYPE = "http://www.w3.org/2001/XMLSchema#boolean"
_XSD_BOOLEAN = {"true": True, "1": True, "false": False, "0": False}
_CHUNK = 1024 * 1024
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_PROLOG_BYTES = 65536
_XML_PROLOG_PREFIX = re.compile(rb"(?:[ \t\r\n]|<!--.*?-->|<\?.*?\?>)*", re.DOTALL)
_XML_ROOT = re.compile(rb"<[A-Za-z_\x80-\xff]")
# Properties that the record keeps under names of its own; every other literal is a property.
_SYNONYMS = {"P90": None, "P107": "Display_Name"}
_DEFINITIONS = {"P97": "DEFINITION", "P325": "ALT_DEFINITION"}
_OWN = frozenset({"NHC0", "P108", "P310", *_SYNONYMS, *_DEFINITIONS})
_TOP_LEVEL = frozenset(f"{_OWL}{name}" for name in ("Class", "Axiom", "AnnotationProperty"))


@dataclass(frozen=True, slots=True)
class Origin:
    """Where the records came from: the archive's address, its member and its SHA-256."""

    archive: str
    member: str
    sha256: str

    def to_dict(self) -> dict[str, str]:
        return {"archive": self.archive, "member": self.member, "sha256": self.sha256}


def archive_path(release: str) -> str:
    """The versioned folder of one release; never the alias of the latest one."""
    return f"/archive/{release}_Release/{ARCHIVE_NAME}"


def _not_published(release: str, url: str, reason: str) -> PlatformError:
    return PlatformError(
        "not_found",
        f"NCIt release {release} is not on the EVS file server under that name ({url}): {reason}. "
        "Check the release name; nothing was imported and the working index is unchanged.",
        identifiers=[release],
    )


def download(
    client: HttpClient, release: str, expected_sha256: str | None
) -> tuple[IO[bytes], Origin]:
    """The verified archive of `release` in a scratch file, and where it came from.

    The file server answers a name it does not have with an HTML page and HTTP 200, so the reply
    must be a ZIP by its content type and by its contents.
    """
    path = archive_path(release)
    url = client.url(path)
    try:
        scratch = TemporaryFile()  # noqa: SIM115 - the caller owns and closes it
    except OSError:
        raise index_storage_error() from None
    try:
        content_type, digest = client.download(path, scratch, MAX_ARCHIVE_BYTES)
        if content_type not in _ZIP_TYPES:
            raise _not_published(release, url, f"the reply is {content_type}, not a ZIP archive")
        if expected_sha256 is not None and digest != expected_sha256:
            raise PlatformError(
                "invalid_request",
                f"The SHA-256 of the archive at {url} is {digest}, which does not match the "
                f"expected {expected_sha256}. Nothing was imported and the working index is "
                "unchanged; check the value or the file server.",
                parameter="sha256",
            )
        _verify_zip(scratch, release, url)
    except BaseException:
        with suppress(OSError):
            scratch.close()
        raise
    return scratch, Origin(url, MEMBER_NAME, digest)


def _verify_zip(archive: IO[bytes], release: str, url: str) -> None:
    """One known member, within its bound, whose CRC holds to the end."""
    try:
        with zipfile.ZipFile(archive) as opened:
            _verify_member(opened, release, url)
    except zipfile.BadZipFile, KeyError, EOFError, zlib.error:
        raise _not_published(release, url, "the reply is not a complete ZIP archive") from None
    except NotImplementedError:
        raise _unreadable("it uses an unsupported ZIP format version") from None
    except ValueError:
        raise _unreadable("its ZIP directory is invalid") from None
    except OSError as error:
        if error.errno != errno.EINVAL:
            raise
        raise _unreadable("its ZIP directory is invalid") from None


def _verify_member(opened: zipfile.ZipFile, release: str, url: str) -> None:
    if opened.namelist() != [MEMBER_NAME]:
        raise _not_published(release, url, f"the archive does not hold {MEMBER_NAME} alone")
    member = opened.getinfo(MEMBER_NAME)
    if member.file_size > MAX_MEMBER_BYTES:
        raise PlatformError(
            "bound_exceeded",
            f"{MEMBER_NAME} exceeds the {MAX_MEMBER_BYTES}-byte limit "
            f"({member.file_size} bytes); check the EVS release archive. Nothing was "
            "imported and the working index is unchanged.",
            bound="MAX_MEMBER_BYTES",
            limit=MAX_MEMBER_BYTES,
            reached=member.file_size,
        )
    if member.compress_type not in _SUPPORTED_COMPRESSION:
        raise _unreadable(f"{MEMBER_NAME} uses unsupported ZIP compression")
    try:
        with opened.open(member) as stream:
            while stream.read(_CHUNK):
                pass
    except RuntimeError:
        raise _unreadable(
            f"{MEMBER_NAME} is encrypted or uses unsupported ZIP compression"
        ) from None


@dataclass(frozen=True, slots=True)
class Header:
    version: str
    date: str


def _root_children(archive: IO[bytes]) -> Iterator[ElementTree.Element]:
    """Yield and release the RDF root's children, keeping parser memory bounded by one node."""
    depth = 0
    root: ElementTree.Element | None = None
    for event, node in _events(archive, ("start", "end")):
        if event == "start":
            root = root if root is not None else node
            depth += 1
            continue
        depth -= 1
        if depth == 1 and root is not None:
            yield node
            root.remove(node)


def header(archive: IO[bytes]) -> Header:
    """The single NCIt ontology header and release, validated before any record."""
    found: Header | None = None
    for node in _root_children(archive):
        if node.tag == f"{_OWL}Ontology":
            if found is not None:
                raise _unreadable("it declares more than one ontology header")
            found = _header_record(node)
    if found is None:
        raise _unreadable("it declares no NCIt ontology header")
    return found


def _header_record(ontology: ElementTree.Element) -> Header:
    if ontology.get(f"{_RDF}about") != _NCIT_ONTOLOGY:
        raise _unreadable("its ontology header is not the NCIt Thesaurus ontology")
    versions = ontology.findall(f"{_OWL}versionInfo")
    if len(versions) != 1 or not (version := versions[0].text):
        raise _unreadable("its NCIt ontology header must declare exactly one release version")
    return Header(version, _iso_date(ontology))


def _iso_date(ontology: ElementTree.Element) -> str:
    text = ontology.findtext(f"{_DC}date", "")
    match = re.fullmatch(r"([A-Z][a-z]+) ([0-9]{1,2}), ([0-9]{4})", text)
    if match is None or match[1] not in _MONTHS:
        raise _unreadable("its dc:date is not a date such as September 28, 2026")
    try:
        return date(int(match[3]), _MONTHS.index(match[1]) + 1, int(match[2])).isoformat()
    except ValueError:
        raise _unreadable("its dc:date is not a valid calendar date") from None


def _unreadable(reason: str) -> PlatformError:
    return PlatformError(
        "upstream_unavailable",
        f"The NCIt release archive cannot be read: {reason}. Nothing was imported and the "
        "working index is unchanged.",
        surface="evs",
    )


def _events(
    archive: IO[bytes], kinds: tuple[Literal["start", "end"], ...]
) -> Iterator[tuple[str, ElementTree.Element]]:
    """Parse the member as it streams, once it is known to declare no document type.

    Entities can only be declared in a document type, so without one the file can neither
    expand entities nor reach another resource; ElementTree fetches no external entity either.
    """
    archive.seek(0)
    with zipfile.ZipFile(archive) as opened:
        with opened.open(MEMBER_NAME) as stream:
            _refuse_document_type(stream.read(_PROLOG_BYTES))
        with opened.open(MEMBER_NAME) as stream:
            try:
                yield from ElementTree.iterparse(stream, events=kinds)  # noqa: S314 - see above
            except LookupError, ValueError:
                raise _unreadable(f"{MEMBER_NAME} uses an unsupported XML encoding") from None
            except ElementTree.ParseError:
                raise _unreadable(f"{MEMBER_NAME} is not complete RDF/XML") from None


def _refuse_document_type(start: bytes) -> None:
    offset = 3 if start.startswith(b"\xef\xbb\xbf") else 0
    prefix = _XML_PROLOG_PREFIX.match(start, offset)
    if prefix is None or _XML_ROOT.match(start, prefix.end()) is None:
        raise _unreadable(f"{MEMBER_NAME} declares a document type or has no root element")


type FileRecord = dict[str, object]
type _Entry = dict[str, object]


def concepts(archive: IO[bytes], header: Header) -> Iterator[FileRecord]:
    """Each class as a file record, its axioms joined; axioms follow their class in the file."""
    reader = _Reader(header)
    for node in _root_children(archive):
        yield from reader.take(node)
    yield from reader.finish()


@dataclass(slots=True)
class _Pending:
    """A class read from the file, waiting for the axioms that follow it."""

    code: str
    record: FileRecord
    statuses: list[str]
    texts: dict[str, list[_Entry]]
    properties: list[_Entry]

    def finished(self) -> FileRecord:
        record = self.record | self.texts | {"active": RETIRED_STATUS not in self.statuses}
        return record | ({"statuses": self.statuses} if self.statuses else {})


class _Reader:
    def __init__(self, header: Header) -> None:
        self.header = header
        self.names: dict[str, str] = {}
        self.pending: _Pending | None = None
        self.done: set[str] = set()
        self.descriptions: set[str] = set()
        self.unmatched_axioms: set[str] = set()

    def take(self, node: ElementTree.Element) -> Iterator[FileRecord]:
        if node.tag == f"{_RDF}Description":
            self._description(node)
            return
        if node.tag not in _TOP_LEVEL:
            return
        if node.tag == f"{_OWL}AnnotationProperty":
            self._declare(node)
        elif node.tag == f"{_OWL}Axiom":
            self._join(node)
        else:
            yield from self._class(node)

    def _description(self, node: ElementTree.Element) -> None:
        about = node.get(f"{_RDF}about", "")
        prefix = f"{_NCIT_ONTOLOGY}#"
        if not about.startswith(prefix):
            return
        code = about.removeprefix(prefix)
        if not re.fullmatch(NCIT_CODE_FORM, code):
            return
        if (self.pending is not None and code == self.pending.code) or code in self.done:
            raise _unreadable(f"rdf:Description for concept {code} is separate from its class")
        self.descriptions.add(code)

    def _class(self, node: ElementTree.Element) -> Iterator[FileRecord]:
        pending = _pending(node, self.header, self.names)
        if pending.code in self.descriptions:
            raise _unreadable(
                f"rdf:Description for concept {pending.code} is separate from its class"
            )
        if pending.code in self.unmatched_axioms:
            raise _unreadable(f"an axiom of concept {pending.code} precedes its class")
        yield from self.finish()
        self.pending = pending

    def finish(self) -> Iterator[FileRecord]:
        if self.pending is not None:
            pending, self.pending = self.pending, None
            if pending.code in self.done:
                raise _unreadable(f"concept {pending.code} appears twice")
            self.done.add(pending.code)
            yield pending.finished()

    def _declare(self, node: ElementTree.Element) -> None:
        if self.pending is not None or self.done:
            raise _unreadable("an annotation property declaration follows a class")
        code, name = node.findtext(f"{_NCIT}NHC0"), node.findtext(f"{_NCIT}P108")
        if code and name:
            self.names[code] = name

    def _join(self, node: ElementTree.Element) -> None:
        source = _resource(node, "annotatedSource")
        if self.pending is not None and source == self.pending.code:
            _annotate(self.pending, node)
        elif source in self.done:
            raise _unreadable(f"an axiom of concept {source} does not follow it")
        elif re.fullmatch(NCIT_CODE_FORM, source):
            self.unmatched_axioms.add(source)


def _resource(node: ElementTree.Element, name: str) -> str:
    element = node.find(f"{_OWL}{name}")
    value = "" if element is None else element.get(f"{_RDF}resource", "")
    return value.rpartition("#")[2]


def _literals(node: ElementTree.Element) -> Iterator[tuple[str, str]]:
    for child in node:
        if child.tag.startswith(_NCIT) and child.text is not None:
            yield child.tag.removeprefix(_NCIT), child.text


def _pending(node: ElementTree.Element, header: Header, names: dict[str, str]) -> _Pending:
    literals = list(_literals(node))
    values = _grouped(literals)
    code_elements = node.findall(f"{_NCIT}NHC0")
    codes = values.get("NHC0", [])
    if len(code_elements) != 1 or len(codes) != 1:
        raise _unreadable("a class must declare exactly one NHC0 code")
    code, name = codes[0], values.get("P108", [""])[0]
    if not code or not name:
        raise _unreadable("a class has no NHC0 code or P108 preferred name")
    if node.get(f"{_RDF}about") != f"{_NCIT_ONTOLOGY}#{code}":
        raise _unreadable("a class's NHC0 code does not match its rdf:about identifier")
    properties = _properties(literals, names)
    record: FileRecord = {
        "code": code,
        "name": name,
        "terminology": "ncit",
        "version": header.version,
        "properties": properties,
    }
    _deprecated(node, record)
    texts = {
        "synonyms": _texts(values, _SYNONYMS, "name"),
        "definitions": _texts(values, _DEFINITIONS, "definition"),
    }
    return _Pending(code, record, list(dict.fromkeys(values.get("P310", []))), texts, properties)


def _deprecated(node: ElementTree.Element, record: FileRecord) -> None:
    elements = node.findall(f"{_OWL}deprecated")
    if len(elements) > 1:
        raise _unreadable("a class declares owl:deprecated more than once")
    if not elements:
        return
    element = elements[0]
    if element.get(f"{_RDF}datatype") != _XSD_BOOLEAN_DATATYPE:
        raise _unreadable("a class has an invalid owl:deprecated datatype")
    value = (element.text or "").strip()
    if value not in _XSD_BOOLEAN:
        raise _unreadable("a class has an invalid owl:deprecated boolean")
    record["deprecated"] = _XSD_BOOLEAN[value]


def _grouped(literals: list[tuple[str, str]]) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    for key, text in literals:
        values.setdefault(key, []).append(text)
    return values


def _properties(literals: list[tuple[str, str]], names: dict[str, str]) -> list[_Entry]:
    """Every literal the record does not keep under a name of its own, with its declared name."""
    properties: list[_Entry] = []
    for key, text in literals:
        if key not in _OWN:
            entry: _Entry = {"code": key, "value": text}
            if name := names.get(key):
                entry["type"] = name
            properties.append(entry)
    return properties


def _texts(values: dict[str, list[str]], kinds: Mapping[str, str | None], key: str) -> list[_Entry]:
    entries: list[_Entry] = []
    for code, kind in kinds.items():
        for text in values.get(code, []):
            entry: _Entry = {key: text, "property": code}
            entries.append(entry | ({"type": kind} if kind else {}))
    return entries


_QUALIFIERS = {"P383": "termType", "P384": "source", "P378": "source"}
_TEXT_FIELDS = {
    **dict.fromkeys(_SYNONYMS, ("synonyms", "name")),
    **dict.fromkeys(_DEFINITIONS, ("definitions", "definition")),
}


def _annotate(pending: _Pending, axiom: ElementTree.Element) -> None:
    """Join an axiom's qualifiers to its matching literal; a second axiom adds an entry."""
    prop = _resource(axiom, "annotatedProperty")
    target = axiom.findtext(f"{_OWL}annotatedTarget")
    entries, record_field = _annotation_entries(pending, prop, target)
    if not entries:
        raise _unreadable(
            f"an axiom of concept {pending.code} annotates a property value it does not state"
        )
    qualifiers = _qualifiers(axiom)
    entry = _unqualified(entries, record_field)
    entry["qualifiers"] = qualifiers
    entry.update((_QUALIFIERS[k], v) for k, v in qualifiers.items() if k in _QUALIFIERS)


def _annotation_entries(
    pending: _Pending, prop: str, target: str | None
) -> tuple[list[_Entry], list[_Entry]]:
    if text_field := _TEXT_FIELDS.get(prop):
        field, key = text_field
        return (
            [
                entry
                for entry in pending.texts[field]
                if (entry["property"], entry[key]) == (prop, target)
            ],
            pending.texts[field],
        )
    return (
        [
            entry
            for entry in pending.properties
            if (entry["code"], entry["value"]) == (prop, target)
        ],
        pending.properties,
    )


def _qualifiers(axiom: ElementTree.Element) -> dict[str, str | list[str]]:
    values = _grouped(list(_literals(axiom)))
    return {key: texts[0] if len(texts) == 1 else texts for key, texts in values.items()}


def _unqualified(entries: list[_Entry], field: list[_Entry]) -> _Entry:
    """The first entry no axiom has qualified yet, or a further copy of the text."""
    entry = next((e for e in entries if "qualifiers" not in e), None)
    if entry is None:
        dropped = {"qualifiers", *_QUALIFIERS.values()}
        entry = {k: v for k, v in entries[0].items() if k not in dropped}
        field.append(entry)
    return entry
