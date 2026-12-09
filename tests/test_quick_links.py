"""Tests for GCP Quick Links and customizable favorites hub."""

import threading
import unittest
from unittest.mock import MagicMock, patch

from gspot.app import GSpotApp
from gspot.config import DEFAULT_QUICK_LINKS, GCP_QUICK_LINKS, GSpotStatus
from gspot.settings import Settings


def find_item(items, text):
    """Returns the menu item with exactly this text."""
    for item in items:
        if getattr(item, "text", None) == text:
            return item
    raise AssertionError(f"no menu item {text!r} in {[getattr(i, 'text', '') for i in items]}")


class TestQuickLinks(unittest.TestCase):
    """Tests for GCP Quick Links menu generation and customization."""

    def setUp(self):
        self.app = GSpotApp.__new__(GSpotApp)
        self.app.settings = Settings()
        self.app.status = GSpotStatus(active_project="my-test-project")
        self.app.icon = MagicMock()
        self.app._is_checking = False
        self.app._last_menu_signature = None
        self.app._lock = threading.RLock()

    def test_default_quick_links_rendered(self):
        items = self.app._build_quick_links_items()
        titles = [item.text for item in items if item.text]
        for key in DEFAULT_QUICK_LINKS:
            title, _ = GCP_QUICK_LINKS[key]
            self.assertIn(f"↗ {title}", titles)

    def test_toggle_quick_link_adds_and_removes(self):
        with patch.object(self.app.settings, "save") as mock_save:
            with patch.object(self.app, "_update_ui") as mock_ui:
                # Add 'bigquery'
                self.app._on_toggle_quick_link("bigquery")
                self.assertIn("bigquery", self.app.settings.quick_links)
                mock_save.assert_called_once()
                mock_ui.assert_called_once()

                # Remove 'bigquery'
                mock_save.reset_mock()
                mock_ui.reset_mock()
                self.app._on_toggle_quick_link("bigquery")
                self.assertNotIn("bigquery", self.app.settings.quick_links)
                mock_save.assert_called_once()
                mock_ui.assert_called_once()

    def test_reset_quick_links(self):
        self.app.settings.quick_links = ["storage"]
        with patch.object(self.app.settings, "save") as mock_save:
            with patch.object(self.app, "_update_ui") as mock_ui:
                self.app._on_reset_quick_links()
                self.assertEqual(self.app.settings.quick_links, list(DEFAULT_QUICK_LINKS))
                mock_save.assert_called_once()
                mock_ui.assert_called_once()

    def test_empty_quick_links_displays_placeholder(self):
        self.app.settings.quick_links = []
        items = self.app._build_quick_links_items()
        titles = [item.text for item in items if item.text]
        self.assertIn("No quick links selected", titles)

    def _click_quotas(self):
        """Clicks the Quotas quick link and returns the URL it opened."""
        title, _ = GCP_QUICK_LINKS["quotas"]
        item = find_item(self.app._build_quick_links_items(), f"↗ {title}")
        with patch("webbrowser.open") as mock_browser:
            item(None)
        mock_browser.assert_called_once()
        return mock_browser.call_args[0][0]

    def test_clicking_a_link_opens_it_for_the_active_project(self):
        _, template = GCP_QUICK_LINKS["quotas"]
        self.assertEqual(self._click_quotas(), template.format(project_id="my-test-project"))

    def test_placeholder_projects_open_the_unscoped_page(self):
        # Regression: "None (Unset)" was treated as a real project and opened
        # ...?project=None (Unset).
        _, template = GCP_QUICK_LINKS["quotas"]
        for placeholder in ("None (Unset)", "N/A", "Searching..."):
            self.app.status = GSpotStatus(active_project=placeholder)
            url = self._click_quotas()
            self.assertEqual(url, template.split("?")[0], placeholder)
            self.assertNotIn("project=", url)


class TestConsoleAndBillingLinks(unittest.TestCase):
    """Open Console / Billing share the placeholder rule with Quick Links."""

    def setUp(self):
        self.app = GSpotApp.__new__(GSpotApp)
        self.app.status = GSpotStatus(active_project="my-test-project")

    def _open(self, handler):
        with patch("webbrowser.open") as mock_browser:
            handler(None, None)
        return mock_browser.call_args[0][0]

    def test_console_uses_the_active_project(self):
        self.assertIn("project=my-test-project", self._open(self.app._on_open_console))

    def test_billing_uses_the_active_project(self):
        self.assertIn("project=my-test-project", self._open(self.app._on_open_billing))

    def test_placeholders_open_unscoped_pages(self):
        for placeholder in ("None (Unset)", "N/A", "Searching...", ""):
            self.app.status = GSpotStatus(active_project=placeholder)
            self.assertEqual(
                self._open(self.app._on_open_console), "https://console.cloud.google.com/"
            )
            self.assertEqual(
                self._open(self.app._on_open_billing), "https://console.cloud.google.com/billing"
            )


if __name__ == "__main__":
    unittest.main()
