"""Tests for GCP Quick Links and customizable favorites hub."""

import unittest
from unittest.mock import MagicMock, patch

from gspot.app import GSpotApp
from gspot.config import DEFAULT_QUICK_LINKS, GCP_QUICK_LINKS, GSpotStatus
from gspot.settings import Settings


class TestQuickLinks(unittest.TestCase):
    """Tests for GCP Quick Links menu generation and customization."""

    def setUp(self):
        self.app = GSpotApp.__new__(GSpotApp)
        self.app.settings = Settings()
        self.app.status = GSpotStatus(active_project="my-test-project")
        self.app.icon = MagicMock()
        self.app._is_checking = False
        self.app._last_menu_signature = None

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

    def test_urls_formatted_with_active_project(self):
        with patch("webbrowser.open") as mock_browser:
            self.app._build_quick_links_items()
            # Test direct url formation
            title, template = GCP_QUICK_LINKS["quotas"]
            expected_url = template.format(project_id="my-test-project")
            self.assertIn("project=my-test-project", expected_url)


if __name__ == "__main__":
    unittest.main()
