import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop_agent.application.settings_service import SettingsService
from desktop_agent.domain.providers import Provider
from desktop_agent.infrastructure.development_secrets import DevelopmentSecretStore


class Store:
    def __init__(self):
        self.keys = {}

    def get(self, provider):
        return self.keys.get(provider)

    def set(self, provider, secret):
        self.keys[provider] = secret

    def delete(self, provider):
        self.keys.pop(provider, None)


class DevelopmentSecretTests(unittest.TestCase):
    def test_precedence_save_delete_and_frozen(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '.env'
            path.write_text('OPENROUTER_API_KEY="development key"\n', encoding='utf-8')
            secure = Store()
            runtime = DevelopmentSecretStore(secure, path)
            self.assertEqual(runtime.get(Provider.OPENROUTER), 'development key')
            self.assertFalse(secure.keys)
            runtime.set(Provider.OPENROUTER, 'saved key')
            self.assertEqual(runtime.get(Provider.OPENROUTER), 'saved key')
            runtime.delete(Provider.OPENROUTER)
            self.assertEqual(runtime.get(Provider.OPENROUTER), 'development key')
            self.assertIsNone(runtime.get(Provider.OPENAI))
            with patch('sys.frozen', True, create=True):
                self.assertIsNone(runtime.get(Provider.OPENROUTER))

    def test_legacy_env_names_and_standard_name_precedence(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '.env'
            path.write_text('OPEN_ROUTER_API_SECRET=legacy-router\nOPEN_AI_API_SECRET=legacy-openai\n', encoding='utf-8')
            runtime = DevelopmentSecretStore(Store(), path)
            self.assertEqual(runtime.get(Provider.OPENROUTER), 'legacy-router')
            self.assertEqual(runtime.get(Provider.OPENAI), 'legacy-openai')
            path.write_text(path.read_text(encoding='utf-8') + 'OPENAI_API_KEY=standard-key\n', encoding='utf-8')
            self.assertEqual(runtime.get(Provider.OPENAI), 'standard-key')

    def test_connection_and_masked_prefix_use_active_key(self):
        class Tester:
            def check(self, provider, model, api_key):
                self.key = api_key

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '.env'
            path.write_text('OPENAI_API_KEY=devkey\n', encoding='utf-8')
            secure = Store()
            tester = Tester()
            service = SettingsService(None, secure, tester, DevelopmentSecretStore(secure, path))
            self.assertFalse(service.has_api_key(Provider.OPENAI))
            self.assertEqual(service.api_key_prefix(Provider.OPENAI), 'devk')
            self.assertTrue(service.test_connection(Provider.OPENAI, 'model').succeeded)
            self.assertEqual(tester.key, 'devkey')
            service.save_api_key(Provider.OPENAI, 'savedkey')
            self.assertTrue(service.has_api_key(Provider.OPENAI))
            self.assertEqual(service.api_key_prefix(Provider.OPENAI), 'save')
            self.assertTrue(service.test_connection(Provider.OPENAI, 'model').succeeded)
            self.assertEqual(tester.key, 'savedkey')


if __name__ == '__main__':
    unittest.main()
