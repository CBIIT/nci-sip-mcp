"""Exercise the omitted arguments at the handler, independently of CLI registration."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import quote

from nci_sip_mcp.caching import cache_call
from nci_sip_mcp.config import Settings
from nci_sip_mcp.context import Context
from nci_sip_mcp.errors import correlated
from nci_sip_mcp.seam import NCIT_NAMESPACE, find_data_elements_for_concept
from nci_sip_mcp.ssis import CADSR_GRAPH, NCIT_GRAPH


class ConceptLookupDefaultTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(correlated("concept-lookup-defaults"))
        self.enterContext(cache_call())
        directory = self.enterContext(TemporaryDirectory())
        self.context = Context(Settings(data_dir=Path(directory)))
        ssis = self.context.ssis
        self.enterContext(
            patch("nci_sip_mcp.http_client._open", side_effect=AssertionError("Unexpected HTTP"))
        )
        graphs = [
            {"graph": NCIT_GRAPH, "version": "26.06e", "date": "2026-06-29"},
            {"graph": CADSR_GRAPH, "date": "2026-06-01"},
        ]
        listing = [{"terminology": "ncit", "version": "26.06e", "tags": {"monthly": "true"}}]
        values = [{"id": "1", "value": "literal", "concept": NCIT_NAMESPACE + "C1"}]
        self.enterContext(patch.object(self.context.evs, "get_terminologies", return_value=listing))
        self.enterContext(patch.object(ssis, "get_graph_identities", return_value=graphs))
        self.enterContext(patch.object(ssis, "count_descendant_concepts", return_value=2))
        self.enterContext(patch.object(ssis, "find_data_elements", side_effect=self.uses))
        self.enterContext(patch.object(ssis, "find_permissible_values", return_value=values))

    @staticmethod
    def uses(_code, *, expand_descendants, maximum):
        ids = ("1", "2") if expand_descendants else ("1",)
        return [
            {
                "id": identifier,
                "labelCount": "1",
                "name": identifier,
                "roles": f"objectClass|{quote(NCIT_NAMESPACE + 'C' + identifier, safe='')}|",
            }
            for identifier in ids[:maximum]
        ]

    def test_omitting_expansion_returns_only_direct_uses(self):
        result = find_data_elements_for_concept(
            self.context, conceptCode="C1", release="26.06e", includePermissibleValues=False
        )
        self.assertEqual([row["dataElement"]["publicId"] for row in result["dataElements"]], ["1"])

    def test_omitting_values_leaves_the_value_collection_out(self):
        result = find_data_elements_for_concept(
            self.context, conceptCode="C1", release="26.06e", expandDescendants=False
        )
        self.assertEqual([row["dataElement"]["publicId"] for row in result["dataElements"]], ["1"])
        self.assertNotIn("permissibleValues", result)
