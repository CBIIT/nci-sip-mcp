"""What a tool parameter means, stated next to the parameter in the handler signature.

The core package does not depend on Pydantic, so a signature cannot carry its `Field`. It carries
`Described` metadata in `Annotated[...]` instead; `server.py` turns it into the description and
the schema keywords of the served input schema, and the CLI ignores it. The nested records of an
argument (TypedDicts) are described with `describe_fields`, which the server adds to the schema.
"""

from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from .validation import RELEASE_FORM, TERMINOLOGY_FORM


@dataclass(frozen=True)
class Described:
    """The plain-word description of a parameter and the constraints the schema states."""

    description: str
    pattern: str | None = None
    min_items: int | None = None
    max_items: int | None = None

    def field_arguments(self) -> dict[str, Any]:
        """The arguments of pydantic's `Field` that state this."""

        stated = {
            "description": self.description,
            "pattern": self.pattern,
            "min_length": self.min_items,
            "max_length": self.max_items,
        }
        return {key: value for key, value in stated.items() if value is not None}


def count_bound(what: str, default: int, maximum: int) -> Described:
    """A count the tool bounds: its default and maximum, which the schema does not enforce."""

    return Described(
        f"{what} Default {default}, at most {maximum}; a larger value is applied as {maximum}."
    )


# Nested records of the arguments, by TypedDict name: the description of each of its fields.
FIELD_DESCRIPTIONS: dict[str, dict[str, str]] = {}


def describe_fields(record: type, **descriptions: str) -> None:
    """State what each field of the TypedDict `record` means; every field needs a text."""

    if record.__name__ in FIELD_DESCRIPTIONS:
        raise TypeError(f"{record.__name__} is described twice")
    if set(descriptions) != set(record.__annotations__):
        raise TypeError(f"{record.__name__} needs one description for each of its fields")
    FIELD_DESCRIPTIONS[record.__name__] = descriptions


Terminology = Annotated[
    str,
    Described(
        "Short lowercase name of the terminology, for example ncit.", pattern=TERMINOLOGY_FORM
    ),
]
Code = Annotated[
    str,
    Described(
        "Code of the concept in that terminology, for example C3262 for NCIt. "
        "Unusable concept identifiers are refused before platform access."
    ),
]
RELEASE_DETAIL_GUIDANCE = (
    "When served release data is unavailable, resolve_release returns current "
    "release information, not the state of the failed response. "
    "details.withheld names received detail values not returned; checkable served releases remain."
)

Release = Annotated[
    str | None,
    Described(
        "Release of the terminology to read, spelled as resolve_release returns it. "
        "For NCIt, leave it unset to use the current release of the configured "
        "channel, kept for stateful handshake HTTP sessions and stdio connections. "
        "Sessionless 2026-07-28 HTTP resolves per call, even in stateful mode; "
        "pass the release from the first result's provenance to keep it stable. "
        "Other terminologies need it. " + RELEASE_DETAIL_GUIDANCE,
        pattern=RELEASE_FORM,
    ),
]
NcitRelease = Annotated[
    str | None,
    Described(
        "NCIt release to use, spelled as resolve_release returns it. "
        "Leave it unset to use the current release "
        "of the configured channel, kept for stateful handshake HTTP sessions "
        "and stdio connections. "
        "Sessionless 2026-07-28 HTTP resolves per call, even in stateful mode; "
        "pass the release from the first result's provenance to keep it stable. "
        + RELEASE_DETAIL_GUIDANCE,
        pattern=RELEASE_FORM,
    ),
]
Cursor = Annotated[
    str | None,
    Described(
        "The nextCursor of the previous page, passed back unchanged to get the next page. "
        "Leave unset for the first page."
    ),
]


class SchemeFilter(TypedDict):
    publicId: str
    version: str


describe_fields(
    SchemeFilter,
    publicId="Public id of the classification scheme, for example 2200621.",
    version="Version of the classification scheme, for example 1.0.",
)


class MatchFilters(TypedDict, total=False):
    context: str
    workflowStatus: str
    registrationStatus: str
    valueDomainType: str
    classificationScheme: SchemeFilter


describe_fields(
    MatchFilters,
    context="Only data elements of this one caDSR context, for example NCIP. A comma is refused: "
    "caDSR would read several contexts.",
    workflowStatus=(
        "Workflow status, for example RELEASED; passed unchanged as a match header. "
        "The server does not compare returned workflow statuses with this filter."
    ),
    registrationStatus=(
        "Registration status as a free string, for example Standard, Superceded or Superseded; "
        "passed unchanged as a match header. The server does not compare returned registration "
        "statuses with this filter."
    ),
    valueDomainType="Only data elements with this value domain type, for example Enumerated.",
    classificationScheme="Only data elements in this classification scheme; give both its "
    "publicId and version.",
)

MatchFiltersInput = Annotated[
    MatchFilters | None,
    Described(
        "Filters sent to caDSR CDE Match. workflowStatus and registrationStatus "
        "are passed unchanged as match headers; the server does not check returned "
        "statuses against them. Leave unset for no filter."
    ),
]
