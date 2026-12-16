import unittest
from unittest.mock import Mock

from desktop_agent.application.input_checks import (
    input_window_is_current,
    text_is_authorized,
)


class InputChecksTests(unittest.TestCase):
    def test_text_authorization_accepts_request_or_prepared_text(self):
        self.assertTrue(text_is_authorized("Umbrella", "Search umbrella", None))
        self.assertTrue(text_is_authorized("Umbrella", "search umbrelal", "Umbrella"))
        self.assertFalse(text_is_authorized("Other", "Search umbrella", None))
        self.assertFalse(text_is_authorized(" ", "Search umbrella", None))


    def test_foreground_and_bounds_must_both_match(self):
        observer = Mock()
        observer.foreground_identity.return_value = (1, 2)
        observer.window_bounds_for_identity.return_value = (0, 0, 100, 100)
        self.assertTrue(input_window_is_current(observer, (1, 2), (0, 0, 100, 100)))
        self.assertFalse(input_window_is_current(observer, (3, 4), (0, 0, 100, 100)))
        self.assertFalse(input_window_is_current(observer, (1, 2), (1, 0, 101, 100)))
