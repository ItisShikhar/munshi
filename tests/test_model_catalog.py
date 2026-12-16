"""Model selectors share curated data and clearly label offline prices."""

import unittest

from desktop_agent.domain.providers import PROVIDERS, TRANSCRIPTION_MODELS
from desktop_agent.infrastructure.providers.model_catalog import model_details, model_metrics


class ModelCatalogTests(unittest.TestCase):
    def test_transcription_choices_include_each_provider_default(self):
        for provider, config in PROVIDERS.items():
            models = {model for _, model in TRANSCRIPTION_MODELS[provider]}
            self.assertIn(config.transcription_placeholder, models)

    def test_reference_prices_identify_their_age_without_extra_icons(self):
        details = model_details("openai", "gpt-transcribe")
        self.assertIn("Reference price checked 2026-12-14", details)
        self.assertIn("may be outdated", details)
        self.assertEqual(sum(icon == "coins" for icon, _ in model_metrics(details)), 1)

    def test_unavailable_speed_is_not_shown_as_a_placeholder(self):
        details = model_details("openai", "gpt-transcribe")
        self.assertNotIn(("clock", "--"), model_metrics(details))
        self.assertIn(("clock", "1.5s"), model_metrics("Input $1 / million tokens  ·  1.5 sec/request (1 past call)"))

    def test_openrouter_uses_live_catalog_pricing(self):
        catalog = {"openai/gpt-6-luna": {"pricing": {"prompt": "0.000001", "completion": "0.000002"}}}
        details = model_details("openrouter", "openai/gpt-6-luna", catalog)
        self.assertIn("Input $1 / million tokens", details)
        self.assertNotIn("Reference price", details)


if __name__ == "__main__":
    unittest.main()
