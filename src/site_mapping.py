"""Map GAM report dimensions to Cityside publication names."""

PUBLICATION_SITES = frozenset(
    {"Berkeleyside", "The Oaklandside", "Richmondside"}
)


def publication_site_from_report_dimensions(
    placement_name, top_level_ad_unit_name
):
    """Return an exact publication name from either GAM report dimension."""
    for dimension_value in (top_level_ad_unit_name, placement_name):
        value = str(dimension_value or "").strip().rstrip("/")
        if not value:
            continue

        # Top-level ad unit values can be supplied as a full inventory path.
        candidate = value.rsplit("/", 1)[-1].strip()
        if candidate in PUBLICATION_SITES:
            return candidate

    return None
