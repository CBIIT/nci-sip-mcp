"""Crafted error and closure scenarios own their exact input contracts before server execution."""

import copy
import json

from nci_sip_acceptance import craft
from nci_sip_acceptance.record import FIXTURES


def test_served_version_scenarios_preserve_the_recorded_content_and_exact_variant_fields():
    recorded = craft.Recorded(FIXTURES)
    documents = craft.error_details_served(recorded)
    variants = {
        "valid": ["Release-1_2.3", "Z99", "7"],
        "invalid": ["not a version", "https://example.org/release", "_suffix"],
        "empty": ["", "", ""],
        "nontext": [None, {}, []],
        "absent": [],
        "partial": ["26.08e", "not a version", "26.09d"],
        "credential": ["acceptance-licence-key"] * 3,
    }
    expected = {}
    for name, versions in variants.items():
        for index, code in enumerate(("C4817", "C12578", "C116977")):
            body = recorded(f"recorded/evs/concepts/{code}.json")["response"]["body"]
            body.pop("version", None)
            if versions:
                body["version"] = versions[index]
            expected[f"scenarios/error-details/served-{name}/concepts/{code}.json"] = {
                "kind": "crafted",
                "requirement": "X-3, X-15: checkable served versions",
                "request": {
                    "surface": "evs",
                    "method": "GET",
                    "path": f"/api/v1/concept/ncit_26.09d/{code}",
                    "params": {"include": ["full"]},
                },
                "response": {"status": 200, "body": body},
            }
    expected["scenarios/error-details/served-credential/settings.json"] = {
        "NCI_SIP_EVS_LICENSE_KEY": "acceptance-licence-key"
    }
    assert documents == expected


def test_registry_scenarios_change_only_the_declared_served_identifier():
    recorded = craft.Recorded(FIXTURES)
    source = craft.cadsr_with_registry_release(recorded)
    prefix = "scenarios/cadsr/with-registry-release/"
    expected = {}
    for name, fields in (
        ("identifier", {"registryRelease": "2026.07.03"}),
        ("empty", {"registryRelease": ""}),
        ("credential", {"registryRelease": "acceptance:credential"}),
        ("absent", {}),
    ):
        element = copy.deepcopy(source[prefix + "data-element-2200604.json"])
        element["response"]["body"].pop("registryRelease", None)
        element["response"]["body"].update(fields)
        element["requirement"] = "X-3, X-15, X-21: no invented caDSR served-identifier form"
        scenario = f"scenarios/error-details/registry-{name}/"
        expected[scenario + "registry-releases.json"] = source[prefix + "registry-releases.json"]
        expected[scenario + "data-element-2200604.json"] = element
    expected["scenarios/error-details/registry-credential/settings.json"] = {
        "NCI_SIP_CADSR_CREDENTIAL": "acceptance:credential"
    }
    assert craft.error_details_registry(recorded) == expected


def test_retry_scenarios_supply_terminal_refusals_exact_headers_and_one_attempt_settings():
    source = craft.Recorded(FIXTURES)("recorded/evs/concepts/C4817.json")
    request = source["request"] | {
        "params": {},
        "ignored": {"include": "the refusal applies to every include"},
    }
    expected = {}
    for name, headers in (
        ("absent", {}),
        ("empty", {"Retry-After": ""}),
        ("invalid", {"Retry-After": "try again soon"}),
        ("ows", {"Retry-After": "0007 \t"}),
        ("digits", {"Retry-After": "0007"}),
        ("imf", {"Retry-After": "Sun, 06 Nov 1994 08:49:37 GMT"}),
        ("rfc850", {"Retry-After": "Sunday, 06-Nov-94 08:49:37 GMT"}),
        ("asctime", {"Retry-After": "Sun Nov  6 08:49:37 1994"}),
        ("credential", {"Retry-After": "acceptance-licence-key"}),
    ):
        scenario = f"scenarios/error-details/retry-{name}/"
        expected[scenario + "concept.json"] = {
            "kind": "crafted",
            "requirement": "X-15: exact RFC 9110 Retry-After or an explicit withheld key",
            "request": request,
            "response": {
                "status": 429,
                "headers": headers,
                "body": {"message": "Too Many Requests"},
            },
        }
        expected[scenario + "settings.json"] = {"NCI_SIP_EVS_MAX_ATTEMPTS": "1"}
    expected["scenarios/error-details/retry-credential/settings.json"][
        "NCI_SIP_EVS_LICENSE_KEY"
    ] = "acceptance-licence-key"
    assert craft.error_details_retry_after(craft.Recorded(FIXTURES)) == expected


def test_closure_boundary_documents_name_the_exact_counter_and_typed_binding():
    documents = craft.ssis_closure_over_limit(craft.Recorded(FIXTURES))
    assert set(documents) == {"scenarios/ssis/closure-over-limit/count.json"}
    document = documents["scenarios/ssis/closure-over-limit/count.json"]
    assert document["response"] == {
        "status": 200,
        "body": {
            "head": {"vars": ["count"]},
            "results": {
                "bindings": [
                    {
                        "count": {
                            "type": "typed-literal",
                            "datatype": "http://www.w3.org/2001/XMLSchema#integer",
                            "value": "1001",
                        }
                    }
                ]
            },
        },
    }
    assert document["request"]["form"]["query"].endswith(
        "SELECT (COUNT(DISTINCT ?concept) AS ?count)\nWHERE { "
        "GRAPH <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> "
        "{ ?concept rdfs:subClassOf* ncit:C17357 . } }"
    )


def test_closure_counters_ignore_requests_without_a_query(tmp_path):
    original = craft.Recorded(FIXTURES)("recorded/ssis-sparql/graph-identities.json")
    directory = tmp_path / "recorded/ssis-sparql"
    directory.mkdir(parents=True)
    for name, request in (
        ("no-form", {}),
        ("no-query", {"form": {}}),
        ("query", {"form": {"query": "rdfs:subClassOf* ncit:C17357"}}),
    ):
        (directory / (name + ".json")).write_text(json.dumps({"request": request}))
    (directory / "graph-identities.json").write_text(json.dumps(original))
    documents = craft.ssis_closure_counts(craft.Recorded(tmp_path))
    assert set(documents) == {"crafted/ssis-closure/C17357.json"}
    assert documents["crafted/ssis-closure/C17357.json"]["response"]["body"]["results"] == {
        "bindings": [
            {
                "count": {
                    "type": "typed-literal",
                    "datatype": "http://www.w3.org/2001/XMLSchema#integer",
                    "value": "1000",
                }
            }
        ]
    }
