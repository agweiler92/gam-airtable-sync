import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from site_mapping import publication_site_from_report_dimensions  # noqa: E402


class PublicationSiteMappingTests(unittest.TestCase):
    def test_uses_top_level_ad_unit_when_placement_is_custom(self):
        self.assertEqual(
            publication_site_from_report_dimensions(
                "Run of Network", "The Oaklandside"
            ),
            "The Oaklandside",
        )

    def test_uses_exact_publication_placement_as_fallback(self):
        self.assertEqual(
            publication_site_from_report_dimensions(
                "Berkeleyside", "Unmapped Ad Unit"
            ),
            "Berkeleyside",
        )

    def test_accepts_terminal_site_name_in_inventory_path(self):
        self.assertEqual(
            publication_site_from_report_dimensions(
                "Run of Network", "/Cityside/The Oaklandside/"
            ),
            "The Oaklandside",
        )

    def test_ignores_unrecognized_dimension_values(self):
        self.assertIsNone(
            publication_site_from_report_dimensions(
                "ROS 300x250", "Home Page"
            )
        )


if __name__ == "__main__":
    unittest.main()
