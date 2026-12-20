"""The identifier forms of the server are the `patterns` of spec/tools.yaml, once."""

import unittest
from pathlib import Path

import yaml

from nci_sip_mcp import validation
from nci_sip_mcp.errors import InputValidationError

ROOT = Path(__file__).resolve().parents[1]
FORMS = {
    "terminology": validation.TERMINOLOGY_FORM,
    "release": validation.RELEASE_FORM,
    "code": validation.NCIT_CODE_FORM,
    "subset": validation.NCIT_SUBSET_FORM,
    "conceptCode": validation.NCIT_CODE_FORM,
    "valueSet": validation.NCIT_CODE_FORM,
    "codes": validation.NCIT_CODE_FORM,
    "publicId": validation.REGISTRY_ID_FORM,
    "dataElementId": validation.REGISTRY_ID_FORM,
    "permissibleValueId": validation.REGISTRY_ID_FORM,
    "version": validation.ITEM_VERSION_FORM,
}


def _stated(form):
    return form["ncit"] if isinstance(form, dict) else form


class IdentifierFormTest(unittest.TestCase):
    def test_every_pattern_of_the_specification_is_the_form_of_that_identifier(self):
        tools = yaml.safe_load((ROOT / "spec/tools.yaml").read_text())
        checked = 0
        for tool, spec in tools.items():
            for parameter, form in (spec.get("patterns") or {}).items():
                with self.subTest(tool=tool, parameter=parameter):
                    self.assertEqual(FORMS[parameter], _stated(form))
                    checked += 1
        self.assertGreater(checked, 30)

    def test_validate_identifier_requires_a_full_match_and_reports_the_form(self):
        for parameter, form, valid, malformed in (
            ("code", validation.NCIT_CODE_FORM, "C3262", ("C0", "c3262", "C")),
            ("publicId", validation.REGISTRY_ID_FORM, "12", ("0", "012")),
            ("version", validation.ITEM_VERSION_FORM, "1.2", ("1.", "1.2.3", ".5")),
            ("release", validation.RELEASE_FORM, "26.09d", ("-26.09d", "26 09")),
        ):
            with self.subTest(parameter=parameter, value=valid):
                self.assertEqual(validation.validate_identifier(valid, form, parameter), valid)
            for value in (*malformed, valid + "\n"):
                with self.subTest(parameter=parameter, value=value):
                    with self.assertRaises(InputValidationError) as raised:
                        validation.validate_identifier(value, form, parameter)
                    self.assertEqual(
                        raised.exception.details,
                        {"parameter": parameter, "reason": f"{parameter} must match {form}"},
                    )
