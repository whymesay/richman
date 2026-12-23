import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from backend.credentials import CredentialStore
from backend.integrations import Integrations
from backend.research_agent_acp import ACPResearchModel
from scripts.acceptance_acp import configure_acp_settings


class AcceptanceScriptTest(TestCase):
    def test_acp_model_cannot_be_enabled_from_feature_environment_variables(self):
        with patch.dict(os.environ, {
            "RICHMAN_CLAUDE_ENABLED": "1",
            "RICHMAN_CLAUDE_PROFILE": "local_gateway",
            "RICHMAN_CLAUDE_ACP_COMMAND": "/tmp/env-acp",
            "RICHMAN_CLAUDE_ACP_ARGS": "--from-env",
        }):
            self.assertIsNone(ACPResearchModel.from_settings({}))

    def test_gateway_defaults_and_no_arguments_are_valid(self):
        with TemporaryDirectory() as folder:
            store = CredentialStore(Path(folder) / "research.sqlite3")
            with patch("backend.research_agent_acp._gateway_env", return_value={
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": "configured/route",
            }) as gateway:
                settings = configure_acp_settings(store, "/tmp/settings-acp", "")
                model = ACPResearchModel.from_settings(settings.values)
                gateway.assert_called_once_with(None)
                self.assertEqual(model.name, "configured/route")
                self.assertEqual(model.args, ())
                settings = configure_acp_settings(store, "/tmp/settings-acp", "", "other/route")
                self.assertEqual(settings.values["RICHMAN_CLAUDE_MODEL"], "other/route")

    def test_acp_acceptance_persists_settings_without_feature_environment_variables(self):
        with TemporaryDirectory() as folder:
            database = Path(folder) / "research.sqlite3"
            credentials = CredentialStore(database)
            with patch.dict(os.environ, {
                "RICHMAN_CLAUDE_ENABLED": "0",
                "RICHMAN_CLAUDE_PROFILE": "direct",
                "RICHMAN_CLAUDE_ACP_COMMAND": "env-acp",
                "RICHMAN_CLAUDE_ACP_ARGS": "--from-env",
            }):
                configure_acp_settings(credentials, "/tmp/settings-acp", "--fixture")
                settings = Integrations(credentials, automatic=False)
                values = settings.values
                model = ACPResearchModel.from_settings(values)

        self.assertEqual(values["RICHMAN_CLAUDE_ENABLED"], "1")
        self.assertEqual(values["RICHMAN_CLAUDE_PROFILE"], "local_gateway")
        self.assertEqual(values["RICHMAN_CLAUDE_ACP_COMMAND"], "/tmp/settings-acp")
        self.assertEqual(values["RICHMAN_CLAUDE_ACP_ARGS"], "--fixture")
        self.assertEqual(model.executable, "/tmp/settings-acp")
        self.assertEqual(model.args, ("--fixture",))
