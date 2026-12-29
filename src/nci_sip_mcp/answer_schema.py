"""Find named answer fields in the adapter's JSON schemas without importing the SDK."""

from __future__ import annotations

from collections.abc import Iterator

type AnswerPath = tuple[str | int, ...]
type Schema = dict[str, object]
type _Visits = frozenset[tuple[str, int]]


def answer_fields(schema: Schema, path: AnswerPath = ()) -> Iterator[tuple[AnswerPath, str]]:
    """Yield wire paths and defining-record fields, optionally under one concrete path.

    An array's representative index is zero. An open object is one opaque field unless
    the schema names properties or constrains its values. Follow a recursive reference
    again only if more of a concrete error path was consumed (e.g. nested truncation).
    """
    definitions = schema.get("$defs", {})
    if not isinstance(definitions, dict):
        raise TypeError("Expected an object for answer schema definitions")
    yield from _fields(schema, definitions, "", "", path, frozenset())


def _fields(
    schema: Schema,
    definitions: dict[str, Schema],
    record: str,
    field: str,
    remaining: AnswerPath,
    seen: _Visits,
) -> Iterator[tuple[AnswerPath, str]]:
    if isinstance(reference := schema.get("$ref"), str):
        name = reference.removeprefix("#/$defs/")
        visit = (name, len(remaining))
        if visit not in seen:
            yield from _fields(
                definitions[name], definitions, name, field, remaining, seen | {visit}
            )
    elif isinstance(variants := schema.get("anyOf"), list):
        for variant in variants:
            if variant.get("type") != "null":
                yield from _fields(variant, definitions, record, field, remaining, seen)
    else:
        yield from _leaf_fields(schema, definitions, record, field, remaining, seen)


def _children(schema: Schema) -> Iterator[tuple[str | int, Schema]]:
    if isinstance(properties := schema.get("properties"), dict):
        yield from properties.items()
    if isinstance(items := schema.get("items"), dict):
        yield 0, items
    if isinstance(values := schema.get("additionalProperties"), dict) and values:
        yield "*", values


def _matches(expected: str | int, step: str | int) -> bool:
    if isinstance(step, int):
        return isinstance(expected, int)
    return step in ("*", expected)


def _named_child(record: str, field: str, step: str | int) -> tuple[str, str]:
    if isinstance(step, str) and step != "*":
        key = f"{record}.{step}"
        return key, key
    return record, field


def _matching_children(
    children: tuple[tuple[str | int, Schema], ...], remaining: AnswerPath
) -> Iterator[tuple[str | int, Schema]]:
    return (
        (step, node) for step, node in children if not remaining or _matches(remaining[0], step)
    )


def _leaf_fields(
    schema: Schema,
    definitions: dict[str, Schema],
    record: str,
    field: str,
    remaining: AnswerPath,
    seen: _Visits,
) -> Iterator[tuple[AnswerPath, str]]:
    children = tuple(_children(schema))
    if not children:
        if field and not remaining:
            yield (), field
        return
    for step, child in _matching_children(children, remaining):
        owner, key = _named_child(record, field, step)
        for suffix, name in _fields(child, definitions, owner, key, remaining[1:], seen):
            yield (step, *suffix), name
