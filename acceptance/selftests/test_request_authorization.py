"""Immutable diagnostic authorization values, private records and binding contracts."""

import math
import sqlite3
import time
from contextlib import closing
from dataclasses import FrozenInstanceError, dataclass, replace
from pathlib import Path

import pytest

from nci_sip_acceptance.request_authorization import (
    Authorization,
    ConceptRequestFamily,
    ExactRequestFamily,
    Limits,
    ReleaseTarget,
    RequestGrant,
    RunDescriptor,
)
from nci_sip_mcp.http_client import RequestPolicyError


def refusal(construct):
    try:
        construct()
    except (
        RequestPolicyError,
        TypeError,
        ValueError,
        AttributeError,
        OverflowError,
        KeyError,
    ) as error:
        return type(error), str(error), error.__cause__
    return None


@pytest.mark.parametrize("value", [None, False, 3, b"a" * 64])
def test_malformed_public_policy_identity_is_terminal(value):
    grant = RequestGrant("GET", "http://127.0.0.1:9/owned", ())
    assert refusal(lambda: Authorization((grant,), Limits(), value)) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )


@pytest.mark.parametrize("value", [None, 3, b"http://127.0.0.1:9/owned"])
def test_malformed_request_destination_is_terminal(value):
    assert refusal(lambda: RequestGrant("GET", value, ())) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )


@pytest.mark.parametrize(
    "field,value", [("run_id", None), ("policy_sha256", 3), ("directory", "/owned")]
)
def test_malformed_private_descriptor_is_terminal(field, value):
    descriptor = RunDescriptor("b" * 32, "a" * 64, Path("/owned"))
    assert refusal(lambda: replace(descriptor, **{field: value})) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )


def test_private_descriptor_record_contract(tmp_path):
    directory = tmp_path / "private-descriptor"
    descriptor = RunDescriptor("b" * 32, "a" * 64, directory)
    record = {"run_id": "b" * 32, "policy_sha256": "a" * 64, "directory": str(directory)}
    assert descriptor.to_record() == record
    assert RunDescriptor.from_record(record) == descriptor
    assert str(directory) not in repr(descriptor)


def binding_authorization():
    grant = RequestGrant(
        "POST",
        "http://127.0.0.1:9/owned?x=1",
        (("Authorization", "Bearer synthetic"), ("accept", "application/json")),
        b"owned",
        "http://127.0.0.1:9/owned",
    )
    return Authorization(
        (grant,),
        Limits(
            logical=2,
            attempts=6,
            per_logical=3,
            concurrent=2,
            seconds=30,
            response_bytes=5,
            total_bytes=64,
        ),
        "a" * 64,
    )


def test_binding_matches_independent_vector():
    # Oracle: independently authored canonical bytes, checked with OpenSSL and Python;
    # literal SHA256 fda8d4aee60307a163d9623b86d720dedc2b90937703dbae62cbf9cb0c7b4ccf.
    assert binding_authorization()._binding().hex() == (
        "fda8d4aee60307a163d9623b86d720dedc2b90937703dbae62cbf9cb0c7b4ccf"
    )


@pytest.mark.parametrize(
    "field,value",
    [
        pytest.param("credential_origin", 7, id="origin-number"),
        pytest.param("credential_origin", b"http://127.0.0.1:9", id="origin-bytes"),
        pytest.param("headers", ("ab",), id="row-string"),
        pytest.param("headers", {"ab": "cd"}, id="outer-mapping"),
        pytest.param("headers", ({"ab": "x", "cd": "y"},), id="row-mapping"),
        pytest.param("headers", (iter(("accept", "json")),), id="row-iterator"),
        pytest.param("headers", iter((("accept", "json"),)), id="outer-iterator"),
        pytest.param("headers", (("accept",),), id="short-row"),
        pytest.param("headers", (("accept", 7),), id="nontext-value"),
        pytest.param("headers", (("accept", "j\x00son"),), id="control-value"),
    ],
)
def test_malformed_grant_shapes_are_terminal(field, value):
    grant = RequestGrant("GET", "http://127.0.0.1:9/owned", ())
    assert refusal(lambda: replace(grant, **{field: value})) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )


@pytest.mark.parametrize(
    "wrap",
    [
        pytest.param(lambda _: 7, id="number"),
        pytest.param(iter, id="iterator"),
        pytest.param(set, id="set"),
    ],
)
def test_malformed_grants_container_is_terminal(wrap):
    grants = binding_authorization().grants
    assert refusal(lambda: Authorization(wrap(grants), Limits(), "a" * 64)) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )


def test_valid_authority_is_an_immutable_snapshot():
    headers = [["X-Allowed", "synthetic-value"]]
    grant = RequestGrant("POST", "http://127.0.0.1:9/owned", headers, b"owned-body")
    grants = [grant]
    authorization = Authorization(grants, Limits(), "a" * 64)
    headers[0][1] = "changed"
    grants.clear()
    assert grant.headers == (("x-allowed", "synthetic-value"),)
    assert grant.body == b"owned-body"
    assert authorization.grants == (grant,)
    with pytest.raises(FrozenInstanceError):
        grant.body = b"changed"


@pytest.mark.parametrize(
    "field,value",
    [
        ("method", "GET"),
        ("url", "http://127.0.0.1:9/owned?x=2"),
        ("headers", (("accept", "text/plain"), ("authorization", "Bearer synthetic"))),
        ("body", b"changed"),
        ("credential_origin", "http://127.0.0.1:9"),
    ],
)
@pytest.mark.parametrize("family", [False, True])
def test_each_request_field_changes_private_binding(field, value, family):
    original = binding_authorization()
    changed = replace(original, grants=(replace(original.grants[0], **{field: value}),))
    if family:
        declared = ExactRequestFamily(original.grants[0])
        changed = replace(original, families=(replace(declared, request=changed.grants[0]),))
        original = replace(original, families=(declared,))
    assert changed._binding() != original._binding()
    assert changed.policy_sha256 == original.policy_sha256 == "a" * 64


@pytest.mark.parametrize(
    "field,value",
    [
        ("logical", 3),
        ("attempts", 5),
        ("per_logical", 2),
        ("concurrent", 1),
        ("seconds", 31),
        ("response_bytes", 6),
        ("total_bytes", 65),
    ],
)
def test_each_limit_changes_private_binding(field, value):
    original = binding_authorization()
    changed = replace(original, limits=replace(original.limits, **{field: value}))
    assert changed._binding() != original._binding()


def test_public_identity_and_header_canonicalization_are_separate():
    original = binding_authorization()
    reordered = replace(
        original.grants[0],
        headers=[
            ["accept", "application/json"],
            ["authorization", "Bearer synthetic"],
        ],
    )
    assert replace(original, grants=[reordered])._binding() == original._binding()
    secret_changed = replace(
        original,
        grants=[
            replace(
                reordered,
                headers=[
                    ["accept", "application/json"],
                    ["authorization", "Bearer changed"],
                ],
            )
        ],
    )
    assert secret_changed._binding() != original._binding()
    assert secret_changed.policy_sha256 == "a" * 64
    assert replace(original, policy_sha256="b" * 64)._binding() != original._binding()


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"logical": True}, id="boolean-counter"),
        pytest.param({"logical": 1.5}, id="noninteger-counter"),
        pytest.param({"attempts": 0}, id="zero-counter"),
        pytest.param({"logical": 0}, id="zero-logical-counter"),
        pytest.param({"logical": -1}, id="negative-counter"),
        pytest.param({"per_logical": 769}, id="per-logical-exceeds-global"),
        pytest.param({"concurrent": 769}, id="concurrency-exceeds-global"),
        pytest.param({"seconds": True}, id="boolean-duration"),
        pytest.param({"seconds": "30"}, id="text-duration"),
        pytest.param({"seconds": None}, id="missing-duration"),
        pytest.param({"seconds": float("nan")}, id="nan-duration"),
        pytest.param({"seconds": float("inf")}, id="infinite-duration"),
        pytest.param({"seconds": 0}, id="zero-duration"),
        pytest.param({"seconds": 10**1000}, id="duration-overflow"),
        pytest.param({"response_bytes": 1, "total_bytes": 1}, id="sentinel-does-not-fit"),
        pytest.param({"total_bytes": 1 << 63}, id="sqlite-counter-overflow"),
        pytest.param(
            {"response_bytes": (1 << 63) - 1, "total_bytes": (1 << 63) - 1}, id="sentinel-overflow"
        ),
    ],
)
def test_limits_refuse_invalid_and_unrepresentable_values(changes):
    with pytest.raises(RequestPolicyError) as refusal_info:
        Limits(**changes)
    error = refusal_info.value
    assert type(error) is RequestPolicyError
    assert str(error) == "Controlled upstream request refused."
    assert error.__cause__ is None
    assert error.reason == "authorization"


def test_exact_defaults_and_native_storage_clock_boundaries():
    limits = Limits()
    assert (
        limits.logical,
        limits.attempts,
        limits.per_logical,
        limits.concurrent,
        limits.seconds,
        limits.response_bytes,
        limits.total_bytes,
    ) == (256, 768, 3, 4, 1800.0, 1048576, 67108864)
    maximum = (1 << 63) - 1
    largest = Limits(
        logical=maximum,
        attempts=maximum,
        per_logical=maximum,
        concurrent=maximum,
        seconds=float.fromhex("0x1.fffffffffffffp+1023"),
        response_bytes=maximum - 1,
        total_bytes=maximum,
    )
    with closing(sqlite3.connect(":memory:")) as connection:
        assert connection.execute(
            "SELECT ?,?,?", (largest.logical, largest.total_bytes, largest.seconds)
        ).fetchone() == (maximum, maximum, largest.seconds)
    assert math.isfinite(time.monotonic() + largest.seconds)
    assert largest.response_bytes + 1 == largest.total_bytes == maximum


@pytest.mark.parametrize(
    "url",
    [
        "ftp://127.0.0.1/owned",
        "ftp://127.0.0.1:9/owned",
        "http:///owned",
        "http://user:synthetic@127.0.0.1/owned",
        "http://user@127.0.0.1/owned",
        "http://127.0.0.1/owned#fragment",
        "http://127.0.0.1/own ed",
        "http://127.0.0.1/owned\x7f",
        "http://127.0.0.1:70000/owned",
        "http://127.0.0.1:0/owned",
        "http://127.0.0.1/%2e%2e/owned",
        "http://127.0.0.1/./owned",
        "http://127.0.0.1/own\\ed",
        "http://127.0.0.1/own%2fed",
        "http://127.0.0.1/own%2Fed",
        "http://127.0.0.1/own%5ced",
        "http://127.0.0.1/own%252fed",
    ],
)
def test_ambiguous_destinations_are_terminal(url):
    with pytest.raises(RequestPolicyError) as refusal_info:
        RequestGrant("GET", url, ())
    error = refusal_info.value
    assert type(error) is RequestPolicyError
    assert str(error) == "Controlled upstream request refused."
    assert error.__cause__ is None
    assert error.reason == "authorization"


@pytest.mark.parametrize(
    "changes",
    [
        {"method": "DELETE"},
        {"body": bytearray(b"mutable")},
        {"headers": (("accept", "json"), ("Accept", "text"))},
        {"credential_origin": "https://127.0.0.1:9/owned"},
        {"credential_origin": "http://127.0.0.2:9/owned"},
        {"credential_origin": "http://127.0.0.1:10/owned"},
        {"credential_origin": "http://127.0.0.1:9/own"},
        {"credential_origin": "http://127.0.0.1:9/owned?q=1"},
        pytest.param({"credential_origin": "http://127.0.0.1:9/ownedX"}, id="shorter-request-path"),
    ],
)
def test_exact_grant_fields_and_credential_destination(changes):
    grant = binding_authorization().grants[0]
    assert refusal(lambda: replace(grant, **changes)) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )


@pytest.mark.parametrize(
    ("credential_path", "request_path"),
    [
        pytest.param("/owned/", "/owned/child", id="trailing-slash-origin"),
        pytest.param("/ownedX", "/ownedX/child", id="literal-origin-suffix"),
    ],
)
def test_credential_destination_admits_owned_child_paths(credential_path: str, request_path: str):
    base = "http://127.0.0.1:9"
    assert (
        refusal(
            lambda: RequestGrant(
                "GET",
                base + request_path,
                (("authorization", "Bearer synthetic"),),
                credential_origin=base + credential_path,
            )
        )
        is None
    )


@pytest.mark.parametrize("missing", ["run_id", "policy_sha256", "directory"])
def test_private_descriptor_refuses_missing_keys(missing):
    record = {"run_id": "b" * 32, "policy_sha256": "a" * 64, "directory": "/owned"}
    del record[missing]
    assert refusal(lambda: RunDescriptor.from_record(record)) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"extra": "synthetic"},
        {"run_id": "b" * 31},
        {"policy_sha256": "A" * 64},
        {"directory": "relative"},
        {"directory": 7},
    ],
)
def test_private_descriptor_refuses_extra_or_malformed_fields(changes):
    record = {"run_id": "b" * 32, "policy_sha256": "a" * 64, "directory": "/owned"} | changes
    assert refusal(lambda: RunDescriptor.from_record(record)) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )


@pytest.mark.parametrize(
    "make,field,value",
    [
        pytest.param(Limits, "logical", 1, id="limits"),
        pytest.param(
            lambda: ReleaseTarget("ncit", ("monthly",)), "channels", ("weekly",), id="target"
        ),
        pytest.param(
            lambda: finite_family_authorization(False).families[0], "correlation", False, id="exact"
        ),
        pytest.param(
            lambda: finite_family_authorization(True).families[0],
            "correlation",
            False,
            id="concept",
        ),
        pytest.param(binding_authorization, "policy_sha256", "b" * 64, id="authorization"),
        pytest.param(
            lambda: RunDescriptor("b" * 32, "a" * 64, Path("/owned")),
            "run_id",
            "c" * 32,
            id="descriptor",
        ),
    ],
)
def test_frozen_authority_records_refuse_reassignment(make, field, value):
    record = make()
    previous = getattr(record, field)
    with pytest.raises(FrozenInstanceError):
        setattr(record, field, value)
    assert getattr(record, field) == previous


@pytest.mark.parametrize(
    "private_value",
    [
        pytest.param("GRANT-URL.invalid", id="url"),
        pytest.param("private-synthetic-header", id="headers"),
        pytest.param("private-synthetic-body", id="body"),
        pytest.param("http://grant-url.invalid/private-destination", id="credential-origin"),
    ],
)
def test_grant_repr_omits_private_fields(private_value):
    # Host case and explicit default port distinguish the URL and destination markers.
    grant = RequestGrant(
        "POST",
        "http://GRANT-URL.invalid:80/private-destination/private-url?private-query=1",
        (("Authorization", "Bearer private-synthetic-header"),),
        b"private-synthetic-body",
        "http://grant-url.invalid/private-destination",
    )
    assert private_value not in repr(grant)


@pytest.mark.parametrize("name", ["\u212aey", "bad:name", "\u03b1lpha"])
def test_original_header_name_grammar_is_terminal(name):
    assert refusal(
        lambda: RequestGrant("GET", "http://127.0.0.1:9/owned", ((name, "synthetic"),))
    ) == (RequestPolicyError, "Controlled upstream request refused.", None)


@pytest.mark.parametrize("name", ["Authorization", "X-EVSRestAPI-License-Key"])
def test_sensitive_header_requires_credential_destination(name):
    with pytest.raises(RequestPolicyError) as refusal_info:
        RequestGrant("GET", "http://127.0.0.1:9/owned", ((name, "synthetic"),))
    error = refusal_info.value
    assert type(error) is RequestPolicyError
    assert str(error) == "Controlled upstream request refused."
    assert error.__cause__ is None
    assert error.reason == "authorization"


@pytest.mark.parametrize("field,value", [("grants", ()), ("grants", (None,)), ("limits", None)])
def test_authorization_refuses_empty_or_wrong_value_records(field, value):
    authorization = binding_authorization()
    assert refusal(lambda: replace(authorization, **{field: value})) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )


@pytest.mark.parametrize("value", [None, []])
def test_private_descriptor_refuses_nonmapping_records(value):
    assert refusal(lambda: RunDescriptor.from_record(value)) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )


@pytest.mark.parametrize(
    "construct",
    [
        pytest.param(lambda: RequestGrant("GET", "http://127.0.0.1:1/owned", ()), id="first-port"),
        pytest.param(lambda: Limits(seconds=0.5), id="positive-fractional-duration"),
    ],
)
def test_valid_low_request_and_time_bounds_are_admitted(construct):
    assert refusal(construct) is None


@pytest.mark.parametrize(
    "scheme,port", [("https", 443), ("http", 80)], ids=["https-443", "http-80"]
)
def test_default_destination_preserves_exact_private_request_identity(scheme, port):
    implicit_url = f"{scheme}://127.0.0.1/owned"
    explicit_url = f"{scheme}://127.0.0.1:{port}/owned"
    assert (
        refusal(lambda: RequestGrant("GET", implicit_url, (), credential_origin=explicit_url))
        is None
    )
    grant = RequestGrant("GET", implicit_url, (), credential_origin=explicit_url)
    assert grant.url == implicit_url
    authority = Authorization((grant,), Limits(), "a" * 64)
    explicit = replace(authority, grants=(replace(grant, url=explicit_url),))
    assert authority._binding() != explicit._binding()


def extended_grant():
    @dataclass(frozen=True, slots=True)
    class ExtendedGrant(RequestGrant):
        _extra: int = 1

    return ExtendedGrant("GET", "http://127.0.0.1:9/owned", ())


def extended_limits():
    @dataclass(frozen=True, slots=True)
    class ExtendedLimits(Limits):
        _extra: int = 1

    return ExtendedLimits()


def extended_authorization():
    @dataclass(frozen=True, slots=True)
    class ExtendedAuthorization(Authorization):
        _extra: int = 1

    return ExtendedAuthorization(binding_authorization().grants, Limits(), "a" * 64)


@pytest.mark.parametrize(
    "construct",
    [
        pytest.param(
            lambda: Authorization((extended_grant(),), Limits(), "a" * 64),
            id="grant-admission",
        ),
        pytest.param(
            lambda: Authorization(binding_authorization().grants, extended_limits(), "a" * 64),
            id="limits-admission",
        ),
        pytest.param(
            lambda: extended_authorization()._binding(),
            id="authorization-binding",
        ),
    ],
)
def test_authorization_refuses_extended_record_shapes(construct):
    assert refusal(construct) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )


@dataclass(frozen=True, init=False, eq=False)
class AttachedText(str):
    _attachment: Path = Path("synthetic-private-attachment")


@dataclass(frozen=True, init=False, eq=False)
class NonfiniteText(str):
    _attachment: float = float("nan")


@dataclass(frozen=True, init=False, eq=False)
class AttachedBytes(bytes):
    _attachment: Path = Path("synthetic-private-attachment")


@dataclass(frozen=True, init=False, eq=False)
class AttachedInteger(int):
    _attachment: float = float("nan")


@pytest.mark.parametrize(
    "field,wrap",
    [
        pytest.param("policy_sha256", AttachedText, id="policy-path"),
        pytest.param("policy_sha256", NonfiniteText, id="policy-nan"),
        pytest.param("method", AttachedText, id="method"),
        pytest.param("url", AttachedText, id="url"),
        pytest.param("headers", AttachedText, id="header-value"),
        pytest.param("headers", NonfiniteText, id="header-nan"),
        pytest.param("body", AttachedBytes, id="body"),
        pytest.param("credential_origin", AttachedText, id="credential-origin"),
        pytest.param("logical", AttachedInteger, id="limit-integer"),
    ],
)
@pytest.mark.parametrize("family", [False, True])
def test_binding_uses_scalar_values_without_dataclass_attachments(field, wrap, family):
    original = binding_authorization()
    if field == "policy_sha256":
        changed = replace(original, policy_sha256=wrap(original.policy_sha256))
    elif field == "logical":
        changed = replace(original, limits=replace(original.limits, logical=wrap(2)))
    else:
        grant = original.grants[0]
        value = getattr(grant, field)
        if field == "headers":
            value = (("authorization", "Bearer synthetic"), ("accept", wrap("application/json")))
        else:
            value = wrap(value)
        changed = replace(original, grants=(replace(grant, **{field: value}),))
    if family:
        original = replace(original, families=(ExactRequestFamily(original.grants[0]),))
        changed = replace(changed, families=(ExactRequestFamily(changed.grants[0]),))
    try:
        result = changed._binding()
    except (RequestPolicyError, TypeError, ValueError) as error:
        result = type(error), str(error)
    assert result == original._binding()


def finite_family_authorization(concept):
    grant = RequestGrant(
        "GET",
        "http://127.0.0.1:9/api/v1/concept/{release}",
        (("accept", "application/json"),),
        credential_origin="http://127.0.0.1:9",
    )
    target = ReleaseTarget("ncit", ("monthly",))
    family = (
        ConceptRequestFamily(grant, ("C4817",), ("summary",), ("parents",), target, True)
        if concept
        else ExactRequestFamily(grant, True, target)
    )
    return replace(binding_authorization(), families=(family,))


@pytest.mark.parametrize("code", ["C0", "C01"])
def test_concept_family_requires_canonical_ncit_codes(code):
    family = finite_family_authorization(True).families[0]
    for valid in ("C1", "C10"):
        assert replace(family, codes=(valid,)).codes == (valid,)
    with pytest.raises(Exception) as refused:
        replace(family, codes=(code,))
    assert (type(refused.value), str(refused.value), refused.value.__cause__) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )
    assert refused.value.reason == "authorization"


@pytest.mark.parametrize("concept", [False, True])
def test_correlation_disabled_family_admits_exact_fixed_metadata(concept):
    original = finite_family_authorization(concept)
    family = replace(original.families[0], correlation=False)
    authority = replace(original, families=(family,))
    url = "http://127.0.0.1:9/api/v1/concept/ncit_26.09e"
    if concept:
        url += "/C4817?include=summary"
    headers = (("accept", "application/json"),)
    expected = RequestGrant("GET", url, headers, credential_origin="http://127.0.0.1:9")
    try:
        admitted = authority.admit("GET", url, headers, None)
    except RequestPolicyError as error:
        admitted = error
    assert admitted == expected
    with pytest.raises(Exception) as denied:
        authority.admit("GET", url, (*headers, ("x-correlation-id", "ungranted")), None)
    assert (type(denied.value), str(denied.value), denied.value.__cause__) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )
    assert denied.value.reason == "authorization"


@pytest.mark.parametrize("concept", [False, True])
@pytest.mark.parametrize("url", [None, 7, b"http://127.0.0.1:9/owned"])
def test_family_malformed_destination_has_sanitized_refusal(concept, url):
    authority = finite_family_authorization(concept)
    with pytest.raises(Exception) as denied:
        authority.admit("GET", url, (("accept", "application/json"),), None)
    assert (type(denied.value), str(denied.value), denied.value.__cause__) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )
    assert denied.value.reason == "authorization"


@pytest.mark.parametrize(
    "suffix",
    [
        "/C4817",
        "/C4817?include=full",
        "/C4817?include=summary&extra=1",
        "/C4817/parents?x=1",
        pytest.param("/C999999998?include=summary", id="unknown-concept"),
    ],
)
def test_single_concept_and_relation_refuse_ungranted_packet(suffix):
    authority = finite_family_authorization(True)
    base = "http://127.0.0.1:9/api/v1/concept/ncit_26.09e"
    headers = (("accept", "application/json"),)
    for valid in ("/C4817?include=summary", "/C4817/parents"):
        assert authority.admit("GET", base + valid, headers, None) == RequestGrant(
            "GET", base + valid, headers, credential_origin="http://127.0.0.1:9"
        )
    with pytest.raises(Exception) as denied:
        authority.admit("GET", base + suffix, headers, None)
    assert (type(denied.value), str(denied.value), denied.value.__cause__) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )
    assert denied.value.reason == "authorization"


def test_exact_family_preserves_blank_query_after_concept_family_declines():
    authority = finite_family_authorization(True)
    concept = authority.families[0]
    search = replace(concept.request, url=concept.request.url + "/search?term=")
    exact = ExactRequestFamily(search, concept.correlation, concept.release)
    authority = replace(authority, families=(concept, exact))
    url = "http://127.0.0.1:9/api/v1/concept/ncit_26.09e/search?term="
    headers = (("accept", "application/json"),)

    assert authority.admit("GET", url, headers, None) == RequestGrant(
        "GET", url, headers, credential_origin="http://127.0.0.1:9"
    )
    with pytest.raises(RequestPolicyError) as denied:
        authority.admit("GET", url.removesuffix("?term="), headers, None)
    assert denied.value.reason == "authorization"


@pytest.mark.parametrize("kind", ["iterator", "foreign", "extended"])
def test_family_constructor_refuses_unsupported_shapes_without_consuming(kind):
    original = finite_family_authorization(False)
    family = original.families[0]

    @dataclass(frozen=True, slots=True)
    class ExtendedFamily(ExactRequestFamily):
        extra: int = 1

    iterator = iter((family,))
    invalid = {
        "iterator": iterator,
        "foreign": (object(),),
        "extended": (ExtendedFamily(family.request, True, family.release),),
    }
    for valid in ([family], (family,)):
        assert replace(original, families=valid).families == (family,)
    with pytest.raises(Exception) as denied:
        replace(original, families=invalid[kind])
    assert (type(denied.value), str(denied.value), denied.value.__cause__) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )
    assert denied.value.reason == "authorization"
    if kind == "iterator":
        assert tuple(iterator) == (family,)


@pytest.mark.parametrize(
    "concept,expected",
    [
        (False, "a8aa4d05deba1f20a1248bcb56c770041c61e0abc27da17d04d2e9656ea4d732"),
        (True, "9559e33f804ea51b3e755535fec3546e37329eb14527080b4bf77f38e9feac16"),
    ],
)
@pytest.mark.parametrize("field", [None, "method", "url", "headers", "credential_origin"])
def test_family_scalar_binding_matches_independent_vector(concept, expected, field):
    original = finite_family_authorization(concept)
    family = original.families[0]
    if field is not None:
        value = (
            (("accept", NonfiniteText("application/json")),)
            if field == "headers"
            else NonfiniteText(getattr(family.request, field))
        )
        family = replace(family, request=replace(family.request, **{field: value}))
    changed = replace(original, families=(family,))
    try:
        result = changed._binding().hex()
    except (RequestPolicyError, TypeError, ValueError) as error:
        result = type(error), str(error)
    # Literal canonical records independently checked with OpenSSL; no serializer oracle.
    assert result == expected


@pytest.mark.parametrize(
    "field,value",
    [
        ("codes", ("C2991",)),
        ("includes", ("full",)),
        ("relations", ("children",)),
        ("release", ReleaseTarget("ncit", ("weekly",))),
        ("correlation", False),
    ],
)
def test_each_concept_family_authority_field_changes_binding(field, value):
    original = finite_family_authorization(True)
    changed = replace(original, families=(replace(original.families[0], **{field: value}),))
    assert changed._binding() != original._binding()


@pytest.mark.parametrize(
    "kind,field,value",
    [
        pytest.param("target", "terminology", 7, id="terminology-type"),
        pytest.param("target", "terminology", "NCIt", id="terminology-grammar"),
        pytest.param("target", "channels", ["monthly"], id="channels-list"),
        pytest.param("target", "channels", (), id="channels-empty"),
        pytest.param("target", "channels", (7,), id="channel-type"),
        pytest.param("target", "channels", (NonfiniteText("monthly"),), id="channel-subclass"),
        pytest.param("target", "channels", ("annual",), id="channel-unknown"),
        pytest.param("target", "channels", ("monthly", "monthly"), id="channel-duplicate"),
        pytest.param("exact", "request", object(), id="request-type"),
        pytest.param("exact", "correlation", 1, id="correlation-type"),
        pytest.param("exact", "release", object(), id="release-type"),
        pytest.param("exact", "release", None, id="unresolved-template"),
        pytest.param("exact", "headers", (("x-correlation-id", "owned"),), id="fixed-and-dynamic"),
        *[
            pytest.param("exact", "headers", ((name, "owned"),), id=f"reserved-{name}")
            for name in (
                "host",
                "content-length",
                "transfer-encoding",
                "connection",
                "proxy-authorization",
                "proxy-connection",
                "expect",
                "upgrade",
                "te",
                "trailer",
                "accept-encoding",
                "cookie",
            )
        ],
        pytest.param("plain", "url", "/owned{", id="unbound-open"),
        pytest.param("plain", "url", "/owned}", id="unbound-close"),
        pytest.param("exact", "url", "/api/v1/version", id="missing-template"),
        pytest.param("exact", "url", "/{release}/{release}", id="repeated-template"),
        pytest.param("exact", "url", "/owned?release={release}", id="query-template"),
        pytest.param("exact", "url", "/prefix{release}", id="embedded-template"),
        pytest.param("exact", "url", "/{release}/{", id="extra-open"),
        pytest.param("exact", "url", "/{release}/}", id="extra-close"),
        pytest.param("concept", "correlation", 1, id="concept-exact-delegation"),
        pytest.param("concept", "method", "POST", id="concept-method"),
        pytest.param("concept", "body", b"{}", id="concept-body"),
        pytest.param("concept", "url", "/other/{release}", id="concept-base"),
        *[
            pytest.param("concept", field, value, id=f"{field}-{defect}")
            for field, valid, bad in (
                ("codes", ("C4817",), ("Cbad",)),
                ("includes", ("summary",), ("summary,",)),
                ("relations", ("parents",), ("parents/child",)),
            )
            for defect, value in (
                ("empty", ()),
                ("list", list(valid)),
                ("duplicate", valid * 2),
                ("type", (7,)),
                ("grammar", bad),
            )
        ],
    ],
)
def test_finite_authority_records_refuse_malformed_fields(kind, field, value):
    declared = finite_family_authorization(True).families[0]
    records = {
        "target": ReleaseTarget("ncit", ("monthly",)),
        "plain": ExactRequestFamily(
            replace(
                finite_family_authorization(False).families[0].request,
                url="http://127.0.0.1:9/owned",
            )
        ),
        "exact": finite_family_authorization(False).families[0],
        "concept": ConceptRequestFamily(
            declared.request,
            declared.codes,
            declared.includes,
            declared.relations,
            declared.release,
        ),
    }
    record = records[kind]
    assert records["plain"].correlation is False and records["concept"].correlation is False
    assert records["target"].channels == ("monthly",)
    assert records["exact"].request.method == records["concept"].request.method == "GET"
    if field in ("headers", "url", "method", "body"):
        changed = "http://127.0.0.1:9" + value if field == "url" else value
        request = replace(record.request, **{field: changed})
        changes = {"request": request}
        if field == "headers" and value == (("x-correlation-id", "owned"),):
            fixed = replace(record, request=request, correlation=False)
            assert fixed.request.headers == value and fixed.correlation is False
    else:
        changes = {field: value}
    with pytest.raises(Exception) as refused:
        replace(record, **changes)
    assert (type(refused.value), str(refused.value), refused.value.__cause__) == (
        RequestPolicyError,
        "Controlled upstream request refused.",
        None,
    )
    assert refused.value.reason == "authorization"
