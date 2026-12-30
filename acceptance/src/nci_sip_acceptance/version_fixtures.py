"""Version conflicts that cannot be requested from live services on demand."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nci_sip_acceptance.craft import Documents, Recorded


def question_versions(recorded: Recorded) -> Documents:
    """Only the question-to-version associations are synthetic. Keep the recorded details."""
    request = recorded("recorded/cadsr/question-text-sex-of-a-person.json")["request"]

    def candidate(name: str) -> dict[str, str]:
        element = recorded(f"recorded/cadsr/data-element-{name}.json")["response"]["body"][
            "DataElement"
        ]
        return {field: element[field] for field in ("publicId", "version")}

    first = candidate("2200604-version-1")
    documents: Documents = {}
    for name, text, rows in [
        ("historical", "Earlier question", [first]),
        ("shared", "Shared question", [candidate("2413218"), candidate("2200604"), first]),
    ]:
        params = request["params"] | {"documentText": [text]}
        documents[f"scenarios/cadsr/question-versions/{name}.json"] = {
            "kind": "crafted",
            "requirement": "get_data_element-2: select only versions matching the question",
            "request": request | {"params": params},
            "response": {"status": 200, "body": {"DataElements": rows}},
        }
    return documents


def member_mismatch(recorded: Recorded, other_release: str) -> Documents:
    """Keep both ValueSet envelopes intact and change only the second member."""
    documents: Documents = {}
    for name, source in [
        ("expand", "recorded/evs-fhir/expand-c85492.json"),
        ("expand-pinned", "crafted/OP-F05/expand-c85492.json"),
    ]:
        original = recorded(source)
        response = original["response"]
        response["body"]["expansion"]["contains"][1]["version"] = other_release
        documents[f"scenarios/valueset/member-mismatch/{name}.json"] = {
            "kind": "crafted",
            "requirement": "X-3: an off-page member names another release",
            "request": original["request"],
            "response": response,
        }
    return documents
