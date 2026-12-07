"""AST identity is a contract independent of the mutation process runner."""

import ast
import unittest
from typing import ClassVar

from scripts.validation.mutation_source import candidates, fingerprint_dump

FINGERPRINT_SOURCE = """def fingerprint(value: str = "ctx=Load()"):
    assigned = value
    return "ctx=Load()"
"""
FINGERPRINT_RETURN_KEY = {
    "file": "src/example.py",
    "qualname": "fingerprint",
    "operator": "return:None",
    "site": "/body/1",
    "context": "3163ffb7b54423f4c5c6140812861d6663e0f0a0d95931c4d0f6885902b63678",
    "original": "11c13472822fbfa58bea0087abb1f480200f45a41c94cedde76db259ca7c79e6",
    "mutated": "e19ede9f5e840ec5e9c3ca6096c7341b0458e6c5c14c80709062e61900e94f51",
}


def return_none_key(source: str) -> dict[str, str]:
    mutants, _ = candidates("src/example.py", source.encode())
    return next(
        mutant.key()
        for mutant in mutants
        if mutant.operator == "return:None" and mutant.site == "/body/1"
    )


class AstFingerprintTest(unittest.TestCase):
    def test_fingerprint_preserves_314_defaults_contexts_and_literal_text(self):
        key = return_none_key(FINGERPRINT_SOURCE)
        self.assertEqual(key, FINGERPRINT_RETURN_KEY)
        changed_name = return_none_key(
            FINGERPRINT_SOURCE.replace("assigned = value", "assigned = other")
        )
        changed_literal = return_none_key(
            FINGERPRINT_SOURCE.replace('return "ctx=Load()"', 'return "ctx=Store()"')
        )
        self.assertNotEqual(changed_name["context"], key["context"])
        self.assertNotEqual(changed_literal["context"], key["context"])
        self.assertNotEqual(changed_literal["original"], key["original"])

    def test_fingerprint_drops_only_empty_lists_the_node_type_declares(self):
        call = ast.parse("f(x)", mode="eval").body
        no_arguments = ast.parse("f()", mode="eval").body
        self.assertIn("args=[Name(id='x', ctx=Load())]", fingerprint_dump(call))
        self.assertNotIn("args=", fingerprint_dump(no_arguments))

        class Untyped(ast.AST):
            _fields = ("a",)

        class Typed(ast.AST):
            _fields = ("a",)
            _field_types: ClassVar[dict[str, object]] = {"a": list[int]}

        class Malformed(ast.AST):
            _fields = ("a",)

        class Scalar(ast.AST):
            _fields = ("a",)
            _field_types: ClassVar[dict[str, object]] = {"a": int}

        untyped, typed, falsy, malformed = Untyped(), Typed(), Typed(), Malformed()
        scalar = Scalar(a=[])
        Malformed._field_types = None  # ast.AST.__init__ rejects a non-dict, so set it afterwards
        untyped.a = []
        typed.a = []
        falsy.a = ()
        malformed.a = []
        self.assertEqual(fingerprint_dump(untyped), "Untyped(a=[])")
        self.assertEqual(fingerprint_dump(typed), "Typed()")
        self.assertEqual(fingerprint_dump(falsy), "Typed(a=())")
        self.assertEqual(fingerprint_dump(malformed), "Malformed(a=[])")
        self.assertEqual(fingerprint_dump(scalar), "Scalar(a=[])")

    def test_import_fingerprints_keep_eager_314_identity_and_distinguish_lazy_imports(self):
        cases = (
            ("import item", "Import(names=[alias(name='item')])"),
            (
                "from pkg import item",
                "ImportFrom(module='pkg', names=[alias(name='item')], level=0)",
            ),
        )
        for text, expected in cases:
            with self.subTest(source=text):
                node = ast.parse(text).body[0]
                field = "is_lazy"
                # Model 3.15's field explicitly when the executing parser is 3.14.
                if field not in node._fields:
                    node._fields = (*node._fields, field)
                setattr(node, field, 0)
                self.assertEqual(fingerprint_dump(node), expected)
                setattr(node, field, 1)
                self.assertEqual(fingerprint_dump(node), expected[:-1] + ", is_lazy=1)")

    def test_non_import_ast_fields_are_not_treated_as_eager_import_defaults(self):
        # A future AST node may reuse an import field name. Only import statements
        # have the eager default whose absence on older parsers should normalize away.
        class FutureNode(ast.AST):
            _fields = ("is_lazy",)

        field = "is_lazy"
        node = FutureNode()
        setattr(node, field, 0)
        self.assertEqual(fingerprint_dump(node), "FutureNode(is_lazy=0)")
        setattr(node, field, 1)
        self.assertEqual(fingerprint_dump(node), "FutureNode(is_lazy=1)")
