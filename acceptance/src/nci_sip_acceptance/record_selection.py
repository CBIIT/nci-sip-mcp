"""Selected recording: reviewed grants, complete preflight, then staged local publication.

No invocation of this module supplies the separate owner decision to record live evidence.
The manifest inventories historical requests; only the delivered compiler grants transport.
"""

from __future__ import annotations

import base64
import json
import shutil
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from types import MappingProxyType
from urllib.parse import urlencode, urlsplit
from urllib.request import Request

import yaml

from nci_sip_acceptance import environments, fixture_server
from nci_sip_acceptance.concepts import CONCEPT_PATH, Answer, ConceptRules, Recording
from nci_sip_acceptance.record import (
    DISCOVERY,
    Planned,
    _split,
    plan,
    reported_releases,
    request_of,
    stale,
)
from nci_sip_acceptance.request_authorization import Authorization, ExactRequestFamily, RequestGrant
from nci_sip_acceptance.request_catalogue import CompiledPolicy, compile_policy
from nci_sip_acceptance.request_supervision import SupervisedRun
from nci_sip_acceptance.request_transport import ERROR_BYTES, ControlledHttpPolicy
from nci_sip_mcp.config import Settings
from nci_sip_mcp.errors import PlatformError, RequestPolicyError
from nci_sip_mcp.request_policy import Exchange
from nci_sip_mcp.traffic_identity import product_user_agent

HTTP_STATUS_MAX = 599  # HTTP's 1xx through 5xx response classes (RFC 9110).


def _mapping(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise ValueError("invalid recording input mapping")
    return dict(value)


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("invalid recording input text")
    return value


def _rows(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        raise ValueError("invalid recording input rows")
    return [_mapping(row) for row in value]


def _file(root: Path, name: str) -> Path:
    relative = PurePosixPath(name)
    if any(
        (
            relative.is_absolute(),
            relative.as_posix() != name,
            "\\" in name,
            name != fixture_server.MANIFEST and relative.suffix != ".json",
            any(part in (".", "..") for part in name.split("/")),
        )
    ):
        raise ValueError("invalid recording output path")
    path = root / relative
    if not path.resolve().is_relative_to(root.resolve()) or any(
        p.is_symlink() for p in (path, *path.parents)
    ):
        raise ValueError("invalid recording output path")
    return path


def _unique(values: list[str] | None, label: str) -> tuple[str, ...]:
    if not values:
        raise ValueError(f"explicit {label} selection is required")
    if len(set(values)) != len(values):
        raise ValueError(f"duplicate {label} selection")
    return tuple(values)


@dataclass(frozen=True, slots=True)
class Selected:
    root: Path
    environment: environments.Environment
    policy: CompiledPolicy
    pin: str
    requests: tuple[str, ...]
    grants: tuple[RequestGrant, ...]
    outputs: tuple[str, ...]
    inputs: Mapping[str, bytes]


def _frozen(section: dict[str, object], inventory: set[str]) -> dict[str, str]:
    raw = _mapping(section.get("frozen", {}))
    if not set(raw) <= inventory:
        raise ValueError("unknown frozen request")
    return {name: _text(reason) for name, reason in raw.items()}


def _surface(environment: environments.Environment, values: list[str] | None) -> tuple[str, ...]:
    surfaces = _unique(values, "surface")
    if any(surface not in environments.SURFACES for surface in surfaces):
        raise ValueError("unknown surface selection")
    if any(environment.origins[surface] is None for surface in surfaces):
        raise ValueError("forbidden surface selection")
    return surfaces


def _grant(
    environment: environments.Environment, policy: CompiledPolicy, request: Planned
) -> RequestGrant:
    origin = environment.origins.get(request.surface)
    if origin is None:
        raise ValueError("forbidden request surface")
    query = urlencode(request.params, doseq=True)
    url = origin.rstrip("/") + request.path + ("?" + query if query else "")
    headers = {"Accept": "application/json"} if request.headers is None else request.headers
    headers = headers | {"User-Agent": product_user_agent()}
    # The delivered compiler grants only GET forms without bodies. Local derivations may
    # retain POST/form metadata, but that is not permission to send it.
    if request.body is not None or request.form is not None:
        raise RequestPolicyError("authorization")
    return policy.authorization.admit(request.method, url, tuple(headers.items()), None)


def _selected_codes(requests: tuple[Planned, ...]) -> set[str]:
    return {
        match["code"]
        for request in requests
        if fixture_server.CONCEPTS in PurePosixPath(request.file).parts
        and (match := CONCEPT_PATH.fullmatch(request.path)) is not None
        and match["code"]
        and not match["relation"]
    }


def _sample(manifest: dict[str, object], target: str) -> tuple[Planned, set[str]]:
    entry = plan(
        {
            "evs": manifest["evs"],
            "record": {
                "requests": [
                    {"fixture": "sample", "surface": "evs", "path": target},
                ]
            },
        }
    )[0]
    match = CONCEPT_PATH.fullmatch(entry.path)
    if match is None:
        raise ValueError("invalid concept sample path")
    codes = {match["code"]} if match["code"] else set(entry.params.get("list", [""])[0].split(","))
    return entry, codes


def _samples(
    manifest: dict[str, object],
    requests: tuple[Planned, ...],
    section: dict[str, object],
    environment: environments.Environment,
    policy: CompiledPolicy,
) -> tuple[Planned, ...]:
    selected_codes = _selected_codes(requests)
    raw = section.get("samples", [])
    if not isinstance(raw, list) or not all(isinstance(target, str) for target in raw):
        raise ValueError("invalid sample declarations")
    samples: list[Planned] = []
    for target in raw:
        entry, codes = _sample(manifest, target)
        if codes & selected_codes:
            _grant(environment, policy, entry)
            samples.append(entry)
    return tuple(samples)


def _derived(section: dict[str, object]) -> tuple[dict[str, object], ...]:
    rows = tuple(_rows(section.get("derived", [])))
    for row in rows:
        _recipe(row)
    names = [_text(row["fixture"]) for row in rows]
    if len(set(names)) != len(names):
        raise ValueError("duplicate derived output")
    return rows


def _recipe(row: dict[str, object]) -> None:
    fields = {"fixture", "from", "path", "requirement"}
    if not fields <= set(row):
        raise ValueError("incomplete derived request declaration")
    for field in fields:
        _text(row[field])


def preflight(root: Path, surfaces: list[str] | None, names: list[str] | None) -> Selected:
    # Check selection before acquisition. A historical manifest never supplies an origin.
    chosen = _unique(names, "request")
    _unique(surfaces, "surface")
    root = root.resolve()
    environment = environments.selection("live")
    if environment is None:
        raise ValueError("explicit live environment is required")
    permitted = _surface(environment, surfaces)
    if environment.credentials:
        raise ValueError("recording requires anonymous public requests")
    environments.validate_live_inputs(environment)
    manifest, inventory, derived = _manifest_plan(root)
    if fixture_server.MANIFEST in chosen and fixture_server.CRAFTED not in manifest:
        raise ValueError("manifest has no declared crafted digest to update")
    return _select(root, environment, permitted, chosen, manifest, inventory, derived)


def _manifest_plan(
    root: Path,
) -> tuple[dict[str, object], list[Planned], tuple[dict[str, object], ...]]:
    try:
        manifest = fixture_server.read_manifest(root)
        section = _mapping(manifest["record"])
        _text(_mapping(manifest["evs"])["release"])
        for row in _rows(section.get("requests", [])):
            _text(row["fixture"])
            _text(row["surface"])
            _request_path(_text(row["path"]))
        return manifest, plan(manifest), _derived(section)
    except (yaml.YAMLError, KeyError, TypeError) as error:
        raise ValueError("invalid fixture recording manifest") from error


def _request_path(target: str) -> tuple[str, dict[str, list[str]]]:
    parsed = urlsplit(target)
    if any((parsed.scheme, parsed.netloc, parsed.fragment, not parsed.path.startswith("/"))):
        raise ValueError("invalid recording request path")
    return _split(target)


def _select(
    root: Path,
    environment: environments.Environment,
    permitted: tuple[str, ...],
    chosen: tuple[str, ...],
    manifest: dict[str, object],
    inventory: list[Planned],
    derived: tuple[dict[str, object], ...],
) -> Selected:
    recorded = _inventory(inventory)
    derivations = {_text(row["fixture"]): row for row in derived}
    all_names = set(recorded) | set(derivations)
    _known_selection(chosen, all_names, _mapping(manifest["record"]))
    request_names = tuple(name for name in chosen if name in recorded)
    selected = tuple(map(recorded.__getitem__, request_names))
    local = tuple(derivations[name] for name in chosen if name in derivations)
    _selected_surfaces(root, selected, local, permitted)
    _dependencies(root, chosen, derived, set(recorded))
    policy = compile_policy(environment)
    grants = tuple(_grant(environment, policy, request) for request in selected)
    samples = _samples(manifest, selected, _mapping(manifest["record"]), environment, policy)
    fixtures = _validate_local(root, manifest, inventory, chosen)
    _validate_samples(fixtures, selected, samples)
    _plan_budget(policy, len(grants), len(samples))
    pin = _text(_mapping(manifest["evs"])["release"])
    narrowed = _restrict(policy, environment, grants, samples)
    return Selected(
        root,
        environment,
        narrowed,
        pin,
        request_names,
        grants,
        chosen,
        MappingProxyType(_snapshot(root)),
    )


def _restrict(
    policy: CompiledPolicy,
    environment: environments.Environment,
    grants: tuple[RequestGrant, ...],
    samples: tuple[Planned, ...],
) -> CompiledPolicy:
    discovery = Planned(
        "pin",
        "evs",
        "/api/v1/metadata/terminologies",
        {
            "terminology": ["ncit"],
            "latest": ["true"],
            "tag": ["monthly"],
        },
    )
    fixed = [_grant(environment, policy, discovery)]
    families: list[ExactRequestFamily] = []
    packets = grants + tuple(_grant(environment, policy, sample) for sample in samples)
    for grant in packets:
        matched, requirement = policy.authorization._match(
            grant.method, grant.url, grant.headers, grant.body
        )
        if requirement is None:
            fixed.append(matched)
        else:
            target, segment = requirement
            # The original compiler already validated exactly one release path segment.
            parsed = urlsplit(matched.url)
            template = parsed._replace(
                path="/".join(
                    "{release}" if part == segment else part for part in parsed.path.split("/")
                )
            ).geturl()
            families.append(
                ExactRequestFamily(
                    RequestGrant(
                        matched.method,
                        template,
                        matched.headers,
                        matched.body,
                        matched.credential_origin,
                    ),
                    release=target,
                )
            )
    authorization = Authorization(
        fixed, policy.authorization.limits, policy.authorization.policy_sha256, families=families
    )
    return replace(policy, authorization=authorization)


def _inventory(inventory: list[Planned]) -> dict[str, Planned]:
    recorded = {request.file: request for request in inventory}
    if len(recorded) != len(inventory):
        raise ValueError("duplicate recording declaration")
    return recorded


def _known_selection(
    chosen: tuple[str, ...], inventory: set[str], section: dict[str, object]
) -> None:
    if not set(chosen) <= inventory | {fixture_server.MANIFEST}:
        raise ValueError("unknown request selection")
    if set(chosen) == {fixture_server.MANIFEST}:
        raise ValueError("request selection must include a fixture")
    if set(chosen) & set(_frozen(section, inventory)):
        raise ValueError("frozen request selection")


def _selected_surfaces(
    root: Path,
    selected: tuple[Planned, ...],
    local: tuple[dict[str, object], ...],
    permitted: tuple[str, ...],
) -> None:
    surfaces = {request.surface for request in selected}
    selected_sources = {request.file: request.surface for request in selected}
    for row in local:
        source_name = _text(row["from"])
        if source_name in selected_sources:
            surface = selected_sources[source_name]
        else:
            source = _mapping(json.loads(_file(root, source_name).read_bytes()))
            surface = _text(_mapping(source["request"])["surface"])
            _derive(root, row)
        # A retained source's surface is provenance, not permission to fetch that source.
        if surface not in environments.SURFACES:
            raise ValueError("unknown retained source surface")
        _derived_request(row, surface)
    if not surfaces <= set(permitted):
        raise ValueError("request is outside surface selection")


def _plan_budget(policy: CompiledPolicy, requests: int, samples: int) -> None:
    limits = policy.authorization.limits
    contacts = requests + samples + bool(requests)
    # The existing EVS resolver may make up to three attempts for its one logical discovery.
    attempts = requests + samples + (limits.per_logical if requests else 0)
    if contacts > limits.logical or attempts > limits.attempts:
        raise ValueError("selected plan exceeds shared request budget")


def _dependencies(
    root: Path, chosen: tuple[str, ...], derived: tuple[dict[str, object], ...], inventory: set[str]
) -> None:
    for row in derived:
        name, source = _text(row["fixture"]), _text(row["from"])
        if source not in inventory:
            raise ValueError("missing derived source declaration")
        if source in chosen and name not in chosen:
            raise ValueError("selected source requires its dependent derived output selection")
        if name in chosen:
            _file(root, name)
            if source not in chosen:
                _mapping(json.loads(_file(root, source).read_bytes()))


def _validate_local(
    root: Path, manifest: dict[str, object], inventory: list[Planned], chosen: tuple[str, ...]
) -> fixture_server.FixtureSet:
    for request in inventory:
        path = _file(root, request.file)
        if (
            not isinstance(request.status, int)
            or not HTTPStatus.CONTINUE <= request.status <= HTTP_STATUS_MAX
        ):
            raise ValueError("invalid expected recording HTTP status")
        if request.file not in chosen and not path.is_file():
            raise ValueError("missing retained recording input")
    fixtures = fixture_server.load_fixtures(root)
    _check_crafted(root)
    problems = stale(root, manifest)
    if problems:
        raise ValueError("leftover recording files")
    return fixtures


class _Entry:
    # The recorder has no independent core quota; all admission belongs to this run's ledger.
    refused_before_entry = False

    def __call__(self) -> None:
        raise RuntimeError("Recorder transport requires atomic entry")

    def invoke[T](self, *, admit: Callable[[], None], operation: Callable[[], T]) -> T:
        admit()
        return operation()


def _fetch(policy: ControlledHttpPolicy, grant: RequestGrant, maximum: int) -> Exchange:
    request = Request(  # noqa: S310 - RequestGrant validates the URL, then the policy re-admits it.
        grant.url, data=grant.body, headers=dict(grant.headers), method=grant.method
    )
    with policy.request(request) as controlled:
        result = controlled.exchange(
            timeout_seconds=Settings().timeout_seconds, response_limit=maximum, on_start=_Entry()
        )
    # The provider exposes at most ERROR_BYTES for an error. At that exact prefix cap,
    # EOF is not certified, so do not publish a possibly truncated source response.
    if result.body_state != "complete" or (
        result.status >= HTTPStatus.MULTIPLE_CHOICES and len(result.body) >= ERROR_BYTES
    ):
        raise ValueError("recording response is incomplete")
    if HTTPStatus.MULTIPLE_CHOICES <= result.status < HTTPStatus.BAD_REQUEST:
        raise ValueError("recording redirects are refused")
    return result


def _body(exchange: Exchange) -> object:
    text = exchange.body.decode("utf-8")
    if not text:
        return None
    if "json" in exchange.headers.get("content-type", "").lower():
        return json.loads(text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _content_pin(selected: Selected, request: Planned, body: object) -> None:
    if request.surface == "evs" and request.file not in DISCOVERY:
        expected = selected.pin.removeprefix("ncit_")
        if reported_releases(body) - {expected, selected.pin}:
            raise ValueError("recording content differs from release pin")


def _document(selected: Selected, request: Planned, exchange: Exchange) -> dict[str, object]:
    if exchange.status != request.status:
        raise ValueError("unexpected recording HTTP status")
    body = _body(exchange)
    _content_pin(selected, request, body)
    response: dict[str, object] = {"status": exchange.status, "body": _fixture_body(body, exchange)}
    if fixture_server.CONCEPTS not in PurePosixPath(request.file).parts:
        response["headers"] = {
            name: value
            for name, value in exchange.headers.items()
            if name not in fixture_server.FRAMING_HEADERS and name != "set-cookie"
        }
    return {
        "kind": "recorded",
        "recorded_on": datetime.now(UTC).date().isoformat(),
        "origin": selected.environment.origins[request.surface],
        "raw_body": base64.b64encode(exchange.body).decode("ascii"),
        "request": request_of(request),
        "response": response,
    }


def _encode(value: dict[str, object]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


def _fixture_body(body: object, exchange: Exchange) -> object:
    # The fixture codec sends strings as literal text, and None as no bytes. Preserve
    # quotes/null text so JSON scalar replies replay as their actual upstream values.
    if isinstance(body, str) or (body is None and exchange.body):
        return exchange.body.decode("utf-8")
    return body


def _derive(stage: Path, row: dict[str, object]) -> dict[str, object]:
    source = _mapping(json.loads(_file(stage, _text(row["from"])).read_bytes()))
    response = _mapping(source["response"])
    request = _mapping(source["request"])
    entry = _derived_request(row, _text(request["surface"]))
    body = response.get("body")
    pin = _text(_mapping(fixture_server.read_manifest(stage)["evs"])["release"]).removeprefix(
        "ncit_"
    )
    if isinstance(body, dict) and "version" in body and body["version"] != pin:
        raise ValueError("derived source differs from release pin")
    return {
        "kind": "crafted",
        "requirement": _text(row["requirement"]),
        "derived_from": row["from"],
        "request": request_of(entry),
        "response": response,
    }


def _derived_request(row: dict[str, object], surface: str) -> Planned:
    _text(row["requirement"])
    path, params = _request_path(_text(row["path"]))
    return Planned(
        _text(row["fixture"]),
        surface,
        path,
        params,
        ignored=_string_map(row.get("ignored", {})),
        method=_text(row.get("method", "GET")),
        headers=_string_map(row.get("headers", {})),
        form=_string_map(row.get("form", {})) or None,
    )


def _string_map(value: object) -> dict[str, str]:
    return {key: _text(item) for key, item in _mapping(value).items()}


def _compare(answer: Answer | None, exchange: Exchange) -> None:
    if answer is None or answer.status != exchange.status:
        raise ValueError("concept sample cannot be composed")
    received = _body(exchange)
    if _ordered(answer.body) != _ordered(received):
        raise ValueError("concept sample differs from recordings")


def _ordered(value: object) -> object:
    if isinstance(value, list) and all(isinstance(row, dict) and "code" in row for row in value):
        return sorted(value, key=lambda row: str(row["code"]))
    return value


def _check_samples(
    selected: Selected, policy: ControlledHttpPolicy, stage: Path, samples: tuple[Planned, ...]
) -> None:
    fixtures = fixture_server.load_fixtures(stage)
    if fixtures.rules is None and samples:
        raise ValueError("concept sample has no composition rules")
    recordings = fixtures.recordings.get(None, {})
    for sample in samples:
        grant = _grant(selected.environment, selected.policy, sample)
        exchange = _fetch(policy, grant, selected.policy.authorization.limits.response_bytes)
        answer = (
            fixtures.rules.answer(
                sample.path, sample.params, lambda release, code: recordings.get((release, code))
            )
            if fixtures.rules
            else None
        )
        _compare(answer, exchange)


def _validate_samples(
    fixtures: fixture_server.FixtureSet, requests: tuple[Planned, ...], samples: tuple[Planned, ...]
) -> None:
    rules = fixtures.rules
    if rules is None:
        if samples:
            raise ValueError("concept samples require composition rules")
        return
    selected = {request.file: request for request in requests}
    recordings = fixtures.recordings.get(None, {})
    for sample in samples:
        if not _sample_available(rules, sample, selected, recordings):
            raise ValueError("concept sample has missing or insufficient retained inputs")


def _sample_available(
    rules: ConceptRules,
    sample: Planned,
    selected: Mapping[str, Planned],
    recordings: Mapping[tuple[str, str], Recording],
) -> bool:
    match = CONCEPT_PATH.fullmatch(sample.path)
    if match is None or not rules.composes(sample.path, sample.params):
        return False
    keys = (
        frozenset({match["relation"]})
        if match["relation"]
        else rules.keys(sample.params.get("include", [rules.default])[0])
    )
    if keys is None:
        return False
    codes = [match["code"]] if match["code"] else sample.params["list"][0].split(",")
    return all(
        _available(
            rules,
            recordings.get((match["terminology"], code)),
            selected.get(f"recorded/evs/concepts/{code}.json"),
            keys,
        )
        for code in codes
    )


def _available(
    rules: ConceptRules, recorded: Recording | None, selected: Planned | None, keys: frozenset[str]
) -> bool:
    if selected is not None:
        covers = rules.keys(selected.params.get("include", [rules.default])[0])
        return covers is not None and (selected.status == HTTPStatus.NOT_FOUND or keys <= covers)
    return recorded is not None and (
        recorded.status == HTTPStatus.NOT_FOUND or keys <= recorded.covers
    )


def _snapshot(root: Path) -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("recording input cannot be a symlink")
        if path.is_file():
            result[path.relative_to(root).as_posix()] = path.read_bytes()
    return result


@contextmanager
def _exclusive(root: Path) -> Iterator[None]:
    lock = root.parent / (root.name + ".recording.lock")
    # O_EXCL serializes publication for this fixture directory, including concurrent operators.
    with lock.open("x"):
        try:
            yield
        finally:
            lock.unlink()


def execute(selected: Selected) -> tuple[str, ...]:
    with (
        _exclusive(selected.root),
        TemporaryDirectory(prefix="selected-recording-", dir=selected.root.parent) as temporary,
    ):
        stage = Path(temporary).resolve() / "fixtures"
        before = _stage_inputs(selected, stage)
        with SupervisedRun.create(selected.policy.authorization, Path(temporary) / "run") as owner:
            policy = ControlledHttpPolicy(owner.run)
            if selected.grants:
                release = selected.policy.select_release(owner.run, channel="monthly")
                if release.pinned_terminology != selected.pin:
                    raise ValueError("recording release pin differs from selected monthly release")
            _record(selected, policy, stage)
        if _snapshot(selected.root) != before:
            raise ValueError("recording inputs changed before publication")
        # Fetch/validation failures reach neither replace below. Individual files are atomic;
        # an I/O failure during several replacements is not a cross-file transaction.
        changed = tuple(
            name for name in selected.outputs if _file(stage, name).read_bytes() != before.get(name)
        )
        for name in changed:
            destination = _file(selected.root, name)
            destination.parent.mkdir(parents=True, exist_ok=True)
            _file(stage, name).replace(destination)
        return changed


def _stage_inputs(selected: Selected, stage: Path) -> dict[str, bytes]:
    before = dict(selected.inputs)
    if _snapshot(selected.root) != before:
        raise ValueError("recording inputs changed after preflight")
    shutil.copytree(selected.root, stage)
    if _snapshot(stage) != before:
        raise ValueError("recording inputs changed while staging")
    return before


def _record(selected: Selected, policy: ControlledHttpPolicy, stage: Path) -> None:
    # The immutable input bytes, not mutable planning dictionaries exposed to a caller,
    # own the recorded request/derivation metadata throughout execution.
    manifest = fixture_server.read_manifest(stage)
    inventory = _inventory(plan(manifest))
    requests = tuple(inventory[name] for name in selected.requests)
    section = _mapping(manifest["record"])
    samples = _samples(manifest, requests, section, selected.environment, selected.policy)
    maximum = selected.policy.authorization.limits.response_bytes
    for request, grant in zip(requests, selected.grants, strict=True):
        document = _document(selected, request, _fetch(policy, grant, maximum))
        path = _file(stage, request.file)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_encode(document))
    for row in _derived(section):
        if _text(row["fixture"]) in selected.outputs:
            destination = _file(stage, _text(row["fixture"]))
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(_encode(_derive(stage, row)))
    _check_crafted(stage, update=fixture_server.MANIFEST in selected.outputs)
    fixture_server.load_fixtures(stage)
    _check_samples(selected, policy, stage, samples)


def _check_crafted(root: Path, *, update: bool = False) -> None:
    from nci_sip_acceptance.craft import _record_digest, craft, digest  # noqa: PLC0415

    manifest = fixture_server.read_manifest(root)
    if fixture_server.CRAFTED not in manifest:
        if update:
            raise ValueError("manifest has no declared crafted digest to update")
        return
    value = digest(craft(root))
    if manifest[fixture_server.CRAFTED] == value:
        return
    if not update:
        raise ValueError("affected crafted digest requires explicit manifest.yaml output selection")
    _record_digest(root, value)


def failure(error: Exception) -> str:
    if isinstance(error, RequestPolicyError):
        return str(error)
    if isinstance(error, PlatformError):
        return "recording release discovery failed"
    if isinstance(error, (OSError, UnicodeError)):
        return "recording I/O or decoding failed"
    if isinstance(error, ValueError):
        return str(error)
    return "recording transport or upstream validation failed"
