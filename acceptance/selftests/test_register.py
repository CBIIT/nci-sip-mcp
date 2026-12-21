"""The register of request forms is generated from the manifest and is current."""

import json
import shutil

import pytest
import yaml

from nci_sip_acceptance.record import FIXTURES
from nci_sip_acceptance.register import REGISTER, main, render

MANIFEST = yaml.safe_load((FIXTURES / "manifest.yaml").read_text(encoding="utf-8"))


def test_the_register_on_disk_is_what_the_manifest_generates():
    views = render()
    on_disk = {path.name: path.read_text(encoding="utf-8") for path in REGISTER.glob("*.md")}

    assert on_disk == views


def test_an_empty_recording_has_no_request_table_that_implies_evidence(tmp_path):
    manifest = {"evs": {"release": "ncit_26.09d"}, "record": {"requests": []}}
    (tmp_path / "manifest.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    recorded = tmp_path / "recorded" / "evs"
    recorded.mkdir(parents=True)
    (recorded / "terminologies.json").write_text(
        json.dumps({"response": {"body": []}}), encoding="utf-8"
    )

    views = render(tmp_path)

    assert set(views) == {"evs.md", "cadsr.md", "ssis.md", "all.md"}
    assert all(section(view, "## Requests") == ["", "None yet.", ""] for view in views.values())
    assert "## Query texts" not in views["ssis.md"]


def test_every_form_names_its_operation_and_why_it_has_this_form():
    entries = [*MANIFEST["record"]["requests"], *MANIFEST["record"].get("derived", [])]

    assert [entry["fixture"] for entry in entries if not entry.get("operation")] == []
    assert [entry["fixture"] for entry in entries if not entry.get("rationale")] == []


def test_each_team_sees_its_own_surfaces_and_the_combined_view_all():
    views = render()
    expand = "/ValueSet/$expand"

    match = "/vmMatch/v1/vmMatch"

    assert expand in views["evs.md"]
    assert expand not in views["cadsr.md"]
    assert match in views["cadsr.md"]
    assert match not in views["evs.md"]
    # The EVS release fallback is the EVS team's; caDSR's want of a release, the caDSR team's.
    assert "## Operations without a pinned form upstream" not in views["cadsr.md"]
    assert "## caDSR: no registry release" not in views["evs.md"]
    assert all("## caDSR: no registry release" in views[view] for view in ("cadsr.md", "all.md"))
    assert all(
        entry["path"].split("?")[0] in views["all.md"] for entry in MANIFEST["record"]["requests"]
    )


def test_the_unpinned_operations_show_the_release_their_payload_reports():
    rows = [
        line
        for line in section(render()["all.md"], "## Operations without a pinned form upstream")
        if line.startswith("| OP-E06 |")
    ]

    assert rows == [
        (
            "| OP-E06 | `GET evs /api/v1/subset/ncit_26.09d/C177537` "
            "| `GET evs /api/v1/subset/ncit/C177537` | 26.09d |"
        )
    ]


def section(view, heading):
    """The lines of `view` from `heading` to the next heading of any level."""

    lines = view.splitlines()
    start = lines.index(heading) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("#")), len(lines))
    return lines[start:end]


def test_what_the_register_asks_of_a_team_comes_before_the_requests():
    view = render()["evs.md"]

    assert view.index("## Operations without a pinned form upstream") < view.index("## Requests")


def test_each_request_says_whether_it_is_recorded_or_crafted_and_for_what():
    subset = ("/subset-gdc-unpinned.json` |", "/OP-E06/subset-gdc.json` |")
    view = render()["evs.md"]
    rows = [line for line in section(view, "## Requests") if line.endswith(subset)]

    assert [row.split(" | ")[3] for row in rows] == [
        "recorded",
        (
            "crafted for OP-E06: every content path accepts {terminology}_{release}. EVS answered"
            ' this pinned path with 404 "Subset not found" on 2 October 2026'
        ),
    ]
    assert "scenarios/" not in "\n".join(section(view, "## Requests"))


def test_a_scenario_states_what_it_provokes_and_a_shared_rationale_once():
    lines = section(render()["evs.md"], "### `release/unknown`")
    rationale = "An unknown release answers 404 on every content path: the server fails closed."

    assert lines[1] == "Every content path of `ncit_99.99z` answers 404. Recorded."
    assert "\n".join(lines).count(rationale) == 1
    assert {line.split(" | ")[-1] for line in lines if line.startswith("| OP-")} == {
        f"`{entry['fixture']}` |"
        for entry in MANIFEST["record"]["requests"]
        if entry["fixture"].startswith("scenarios/release/unknown/")
    }


def test_a_crafted_scenario_names_its_requirement_and_counts_its_fixtures():
    view = render()["evs.md"]
    assert section(view, "### `license/restricted`")[1] == (
        "403 without the licence key; invented content with it. Recorded. Crafted, 10 fixtures, for"
        " A7.5: EVS refuses every request for mdr without the licence key. Crafted, 11 fixtures,"
        " for E-7, A7.5: the licence key sent from configuration."
    )
    assert section(view, "### `traversal/starvation`")[1] == (
        "One concept has 300 roles and 2 associations, and another 300 associations and 2 roles,"
        " to the same targets. Crafted, 304 fixtures, for A5.5: a budget per relationship kind;"
        " no kind starved."
    )


def test_the_evs_view_states_the_concept_rules_the_ignored_parameters_and_each_rationale():
    views = render()
    view = views["evs.md"]
    unknown = section(view, "### `release/unknown`")
    version = next(line for line in section(view, "## Requests") if "/api/v1/version`" in line)

    assert "## Concept requests answered by rule" in view
    assert "## Concept requests answered by rule" not in views["cadsr.md"]
    assert all("| 404; every parameter ignored |" in line for line in unknown if "`GET " in line)
    assert "| The furnished server's CLI release-info reads it;" in version


@pytest.mark.parametrize("change", ["undescribed", "absent"])
def test_every_scenario_of_the_set_is_described_in_the_manifest_and_no_other(tmp_path, change):
    root = shutil.copytree(FIXTURES, tmp_path / "fixtures")
    if change == "undescribed":
        (root / "scenarios" / "release" / "new").mkdir()
        shutil.copy(root / "recorded/evs/version.json", root / "scenarios/release/new/v.json")
    else:
        shutil.rmtree(root / "scenarios" / "batch")

    name = "release/new" if change == "undescribed" else "batch/silent-drop"
    expected = f"describes the scenarios of the fixture set and no others: {name}$"
    with pytest.raises(ValueError, match=expected):
        render(root)


def test_a_cell_escapes_the_pipe_that_would_end_it():
    assert "Thesaurus.owl\\|26.09d" in render()["evs.md"]


def test_the_command_writes_the_views_next_to_the_fixtures(tmp_path, capsys):
    views = render()
    shutil.copytree(FIXTURES, tmp_path / "fixtures")

    assert main(["--fixtures", str(tmp_path / "fixtures")]) == 0

    observed = capsys.readouterr()
    assert (observed.out, observed.err) == (
        f"Wrote the register to {tmp_path / 'request-forms'}.\n",
        "",
    )
    assert {
        path.name: path.read_text(encoding="utf-8")
        for path in (tmp_path / "request-forms").glob("*.md")
    } == views


def test_a_held_request_keeps_its_reason_and_its_local_derivation_keeps_its_own_rationale(tmp_path):
    source = "recorded/evs/held.json"
    manifest = {
        "evs": {"release": "ncit_26.09d"},
        "record": {
            "requests": [
                {
                    "fixture": source,
                    "surface": "evs",
                    "path": "/api/v1/concept/ncit_26.09d/C1",
                    "operation": "OP-E01",
                    "rationale": "retained source",
                }
            ],
            "frozen": {source: "held pending owner decision"},
            "derived": [
                {
                    "fixture": "crafted/held.json",
                    "from": source,
                    "path": "/api/v1/concept/ncit_26.09d/C1/children",
                    "operation": "OP-E02",
                    "requirement": "example-pin",
                    "rationale": "local derivation only",
                }
            ],
        },
    }
    (tmp_path / "manifest.yaml").write_text(yaml.safe_dump(manifest))
    recorded = tmp_path / "recorded/evs"
    recorded.mkdir(parents=True)
    (recorded / "terminologies.json").write_text(json.dumps({"response": {"body": []}}))
    (recorded / "held.json").write_text(json.dumps({"response": {"body": {}}}))
    expected = [
        (
            "| OP-E01 | `GET evs /api/v1/concept/ncit_26.09d/C1` | 200 | recorded | "
            "retained source Frozen: held pending owner decision | `recorded/evs/held.json` |"
        ),
        (
            "| OP-E02 | `GET evs /api/v1/concept/ncit_26.09d/C1/children` | 200 | "
            "crafted for example-pin | local derivation only | `crafted/held.json` |"
        ),
    ]
    views = render(tmp_path)
    for name in ("all.md", "evs.md"):
        assert [
            line for line in section(views[name], "## Requests") if line.startswith("| OP-")
        ] == expected
    assert section(views["cadsr.md"], "## Requests") == ["", "None yet.", ""]


def test_the_unpinned_list_holds_each_content_form_without_a_release_and_what_it_reports():
    rows = [
        line.split(" | ")
        for line in section(render()["all.md"], "## Operations without a pinned form upstream")
        if line.startswith("| ") and not line.startswith("| Operation")
    ]
    reported = {served.strip("`"): release.rstrip(" |") for *_, served, release in rows}
    maps = "GET evs /api/v1/mapset/NCIt_Maps_To_GDC/maps?term="
    expand = "GET evs-fhir /ValueSet/$expand?url=http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl"

    assert reported == {
        "GET evs /api/v1/subset/ncit/C177537": "26.09d",
        "GET evs /api/v1/mapset?include=minimal": reported[
            "GET evs /api/v1/mapset?include=minimal"
        ],
        "GET evs /api/v1/mapset/NCIt_Maps_To_GDC": "26.09d",
        f"{maps}Ewing sarcoma&fromRecord=0&pageSize=10": "26.09d",
        f"{maps}C4817&fromRecord=0&pageSize=10": "26.09d",
        # GDC maps none of C116977: an empty answer reports no release.
        f"{maps}C116977&fromRecord=0&pageSize=10": "none",
        "GET evs /api/v1/mapset/NCIt_to_ChEBI_Mapping": "June2026",
        # OP-E25 rows report a source terminology version, not the mapset version.
        "GET evs /api/v1/mapset/NCIt_to_ChEBI_Mapping/maps?fromRecord=0&pageSize=3": "26.06e",
        "GET evs /api/v1/mapset/NCIt_to_ChEBI_Mapping/maps?fromRecord=3&pageSize=3": "26.06e",
        f"{expand}?fhir_vs=C85492": "26.09d",
    }
    assert "26.09d" in reported["GET evs /api/v1/mapset?include=minimal"].split(", ")


def test_a_form_shows_the_method_headers_and_body_it_is_made_with():
    view = render()["cadsr.md"]
    rows = [line for line in view.splitlines() if "| OP-M02 |" in line]
    html = [line for line in view.splitlines() if "data-element-2200604-html" in line]

    assert rows
    assert rows[0].startswith(
        "| OP-M02 | `POST cadsr /vmMatch/v1/vmMatch` with `Accept: application/json`, "
        "`Content-Type: application/json`, `matchType: Restricted`, `function: match`, "
        'body `[{"name": "Male"}]` |'
    )
    assert "`GET cadsr /NCIAPI/1.0/api/DataElement/2200604` with no header |" in html[0]


def test_the_shared_si_view_publishes_each_query_text_its_request_carries():
    views = render()
    queries = views["ssis.md"].partition("## Query texts")[2]
    # In a form's query field, or as the body of a direct POST.
    texts = [
        (entry["fixture"], name, text)
        for entry in MANIFEST["record"]["requests"]
        if entry["surface"] == "ssis-sparql"
        for name, text in (entry.get("form") or {"body": entry["body"]}).items()
    ]

    assert {name for _, name, _ in texts} == {"query", "body"}
    assert all(
        f"### `{fixture}`: `{name}`\n\n```sparql\n{text}\n```" in queries
        for fixture, name, text in texts
    )
    assert "## Shared SI: graph identities, and the query text" in views["ssis.md"]
    assert "## Query texts" not in views["cadsr.md"]
    assert "/si-api/v1/" not in views["evs.md"]
