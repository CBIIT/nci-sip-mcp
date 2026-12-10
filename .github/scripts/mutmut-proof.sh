#!/usr/bin/env bash
# Bounded adoption witnesses. The native gate still supplies this run's coverage fragments.
set -euo pipefail
shopt -s nullglob

if [[ $# != 3 ]]; then
  printf 'Usage: %s <unit|selftest|fixture> <coverage-directory> <fresh-scratch-directory>\n' "$0" >&2
  exit 2
fi

domain=$1
coverage_directory=$2
scratch=$3
if [[ -e "$scratch" ]]; then
  printf 'Proof requires a fresh scratch directory: %s\n' "$scratch" >&2
  exit 2
fi
root=$PWD
tooling=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
evidence=$scratch/evidence
mkdir -p "$evidence"
head=$(git rev-parse HEAD)
printf '%s\n' "$head" | tee "$evidence/head.txt"
package=.
pytest_args=(--rootdir=.)

case "$domain" in
  unit)
    source_file=src/nci_sip_mcp/validation.py
    function=validate_ncit_code
    nodes=(tests/test_cli.py::ProcessTest::test_results_go_to_stdout_and_diagnostics_to_stderr
      tests/test_validation.py::ValidationTest::test_a_valid_choice_is_returned_without_changing_its_value)
    mutants=(nci_sip_mcp.validation.x_validate_ncit_code__mutmut_3 nci_sip_mcp.validation.x_validate_ncit_code__mutmut_16)
    assets=(spec test_support QUICKSTART.md ARCHITECTURE.md)
    ;;
  fixture)
    source_file=src/nci_sip_mcp/handlers.py
    function=list_terminologies
    nodes=(acceptance/tests/test_evs.py::test_every_terminology_the_platform_serves_is_listed_with_its_current_release)
    mutants=(nci_sip_mcp.handlers.x_list_terminologies__mutmut_6)
    pytest_args=(--rootdir=. -c acceptance/pyproject.toml)
    assets=(acceptance spec test_support scripts)
    ;;
  selftest)
    package=acceptance
    source_file=acceptance/src/nci_sip_acceptance/results.py
    function=bare_code
    nodes=(selftests/test_results.py::test_a_recorded_sparql_answer_reads_as_rows_of_values_and_bare_codes)
    mutants=(nci_sip_acceptance.results.x_bare_code__mutmut_1 nci_sip_acceptance.results.x_bare_code__mutmut_2)
    assets=(spec test_support fixtures selftests)
    ;;
  *) exit 2 ;;
esac

coverage_flags=()
for fragment in "$coverage_directory"/mutation-coverage-"$domain"-*/*.json; do
  coverage_flags+=(--coverage "$fragment")
done
if [[ ! ${coverage_flags[0]+present} ]]; then
  printf 'No native coverage artifacts for %s\n' "$domain" | tee "$evidence/coverage-error.log" >&2
  exit 2
fi

mkdir -p "$scratch/source"
git archive "$head" | tar -xf - -C "$scratch/source"
project=$scratch/source/$package
relative=${source_file#"$package"/}
if [[ "$package" == acceptance ]]; then
  cp -R "$scratch/source/spec" "$scratch/source/test_support" "$project/"
fi

json_array() { jq -nc --args '$ARGS.positional' -- "$@"; }
{
  printf '\n[tool.mutmut]\nsource_paths = ["src"]\nuse_git_change_detection = false\n'
  printf 'only_mutate = %s\n' "$(json_array "$relative")"
  printf 'also_copy = %s\n' "$(json_array "${assets[@]}")"
  printf 'pytest_add_cli_args_test_selection = %s\n' "$(json_array "${nodes[@]}")"
  printf 'pytest_add_cli_args = %s\n' "$(json_array -n 0 --no-cov "${pytest_args[@]}")"
} >> "$project/pyproject.toml"

fixture_environment() {
  export NCI_SIP_ACCEPTANCE_MODE=fixture NCI_SIP_ACCEPTANCE_REGISTRY_RELEASE=required
  export NCI_SIP_ACCEPTANCE_SECURITY_SERVER="python $1/scripts/permissions_fixture.py"
  # shellcheck disable=SC2016 # Expanded by the fixture when it has generated the index codes.
  export NCI_SIP_ACCEPTANCE_PREPARE='nci-sip-mcp index-sample $(cat "$NCI_SIP_ACCEPTANCE_INDEX_CODES")'
}

baseline_path="$project/src"
if [[ "$domain" == fixture ]]; then
  fixture_environment "$project"
  baseline_path="$baseline_path:$project/acceptance/src"
fi
for i in "${!nodes[@]}"; do
  pdm run -p "$tooling" --working-dir "$project" --env "PYTHONPATH=$baseline_path" pytest "${pytest_args[@]}" \
    -n 0 --no-cov -q --junitxml "$evidence/baseline-$i.xml" "${nodes[i]}" \
    | tee "$evidence/baseline-$i.log"
done
pdm run -p "$tooling" python - "$evidence" "${nodes[@]}" <<'PYTHON'
import json
import sys
from pathlib import Path
from xml.etree import ElementTree

evidence = Path(sys.argv[1])
durations = {}
for index, node in enumerate(sys.argv[2:]):
    tests = ElementTree.parse(evidence / f"baseline-{index}.xml").findall(".//testcase")
    if len(tests) != 1 or any(tests[0].find(kind) is not None for kind in ("failure", "error", "skipped")):
        raise SystemExit(f"Expected a single successful baseline for {node}")
    durations[node] = float(tests[0].attrib["time"])
(evidence / "durations.json").write_text(json.dumps(durations) + "\n")
PYTHON

pdm run -p "$tooling" --working-dir "$project" --env "PYTHONPATH=$tooling" python -m scripts.validation.mutmut_bridge \
  --root "$root" --package "$package" --domain "$domain" --durations "$evidence/durations.json" \
  --function "$source_file" "$function" "${coverage_flags[@]}" 2>&1 | tee "$evidence/bridge.log"
cp "$project/mutants/mutmut-stats.json" "$evidence/seeded-stats.json"

# Python caches missing PYTHONPATH directories during startup, before Mutmut copies in source.
mkdir -p "$project/mutants/src"
mutant_path="$project/mutants/src"
if [[ "$domain" == fixture ]]; then
  fixture_environment "$project/mutants"
  mkdir -p "$project/mutants/acceptance/src"
  mutant_path="$mutant_path:$project/mutants/acceptance/src"
fi
pdm run -p "$tooling" --working-dir "$project" --env "PYTHONPATH=$mutant_path" mutmut run --max-children 1 \
  "${mutants[@]}" 2>&1 | tee "$evidence/mutmut.log"
cp "$project/mutants/$relative.meta" "$evidence/raw-meta.json"
jq -e --argjson keys "$(json_array "${mutants[@]}")" '
  .exit_code_by_key as $raw
  | if $raw[$keys[0]] != 1 or (($keys | length) == 2 and $raw[$keys[1]] != 0)
    then error("Expected raw pytest exit 1 for the kill and raw exit 0 for the survivor")
    else $keys | map({key: ., value: $raw[.]}) | from_entries
    end' "$evidence/raw-meta.json" | tee "$evidence/verdict.json"
