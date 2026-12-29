"""The secured prompt catalogue requires the same mandatory grants as its tools."""

import time

from mcp.shared.exceptions import MCPError

from fakes import MCPSessionTestCase
from nci_sip_mcp.context import Context
from nci_sip_mcp.permissions import Authority, Principal


class PromptPermissionsTest(MCPSessionTestCase):
    def setUp(self):
        super().setUp()
        self.context = Context(self.settings)

    def test_prompts_require_the_unconditional_grants_behind_named_tools(self):
        cases = (
            (
                "uscdi_cancer_curation",
                {"element": "Diagnosis"},
                "ground_value",
                {"resolve_release", "search_concepts", "match_value_meanings"},
                {"get_concept", "find_data_elements_for_concept"},
            ),
            (
                "cross_program_harmonization",
                {"first_dictionary": "First", "second_dictionary": "Second"},
                "harmonize_data_dictionary",
                {"resolve_release", "get_data_element", "find_data_elements_for_concept"},
                {"match_data_elements"},
            ),
        )
        for prompt, arguments, tool, others, mandatory in cases:
            with self.subTest(prompt=prompt):
                self.assert_prompt_access(prompt, arguments, tool, {tool} | others, False)
                self.assert_prompt_access(
                    prompt, arguments, tool, {tool} | others | mandatory, True
                )

    def assert_prompt_access(self, prompt, arguments, tool, grants, available):
        async def resolve():
            return Authority(
                Principal("https://issuer.example", "fixture-reviewer"),
                frozenset(grants),
                "prompt-policy",
                time.time() + 60,
            )

        async def check(client):
            tools = {entry.name for entry in (await client.list_tools()).tools}
            prompts = {entry.name for entry in (await client.list_prompts()).prompts}
            self.assertIs(tool in tools, available)
            self.assertIs(prompt in prompts, available)
            if available:
                self.assertTrue((await client.get_prompt(prompt, arguments)).messages)
            else:
                with self.assertRaises(MCPError) as refused:
                    await client.get_prompt(prompt, arguments)
                self.assertEqual(refused.exception.error.data["error"]["code"], "permission_denied")

        self.session(check, authority_resolver=resolve)
