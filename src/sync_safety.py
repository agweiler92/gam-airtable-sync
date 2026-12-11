"""Pure validation and planning helpers for the GAM to Airtable sync."""

import re


_ORDER_RESOURCE = re.compile(
    r"^networks/(?P<network>[1-9][0-9]*)/orders/(?P<order>[1-9][0-9]*)$"
)
SYNC_EXCLUSION_NOTE_PREFIX = (
    "Excluded from GAM sync per user confirmation:"
)
# These GAM orders were intentionally removed from Airtable by the user.
# Keep their stable GAM IDs excluded so future syncs do not recreate them.
SYNC_EXCLUDED_ORDER_IDS = frozenset(
    {
        "4061695160",
        "4153988302",
        "4274856713",
        "4274545913",
    }
)
SYNC_EXCLUDED_ORDER_NAMES = frozenset(
    {"UT | December 2026", "VR | December 2026"}
)


class SyncSafetyError(ValueError):
    """Raised when the sync cannot prove its IDs are safe to use."""


def extract_order_id(order, expected_network_code=None):
    """Return the numeric ID from a canonical GAM Order resource name."""
    resource_name = getattr(order, "name", None)
    match = _ORDER_RESOURCE.fullmatch(resource_name or "")
    if not match:
        raise SyncSafetyError(
            "GAM order is missing a valid resource name; refusing to sync."
        )

    network_code = match.group("network")
    if expected_network_code and network_code != str(expected_network_code):
        raise SyncSafetyError(
            f"GAM order belongs to network {network_code}, expected "
            f"{expected_network_code}; refusing to sync."
        )
    return match.group("order")


def _normalize_order_id(value, *, source):
    if isinstance(value, bool):
        raise SyncSafetyError(f"Invalid {source} GAM Order ID {value!r}.")
    if isinstance(value, int):
        normalized = str(value)
    elif isinstance(value, float) and value.is_integer():
        normalized = str(int(value))
    else:
        normalized = str(value).strip() if value is not None else ""
    if not normalized:
        return None
    if not normalized.isdecimal() or int(normalized) <= 0:
        raise SyncSafetyError(
            f"Invalid {source} GAM Order ID {value!r}; expected a positive "
            "integer. Refusing to sync."
        )
    return str(int(normalized))


def index_existing_records(records):
    """Index records by valid GAM ID; reject zero, malformed, or duplicate IDs."""
    existing = {}
    for record in records:
        fields = record.get("fields", {})
        raw_id = fields.get("GAM Order ID")
        if raw_id is None or (isinstance(raw_id, str) and not raw_id.strip()):
            continue

        order_id = _normalize_order_id(raw_id, source="Airtable")
        if order_id in existing:
            first = existing[order_id].get("id", "unknown")
            second = record.get("id", "unknown")
            raise SyncSafetyError(
                f"Duplicate Airtable GAM Order ID {order_id} on records "
                f"{first} and {second}; refusing to sync."
            )
        existing[order_id] = record
    return existing


def excluded_order_names(records):
    """Return order names explicitly marked as excluded by the user."""
    excluded = set()
    for record in records:
        fields = record.get("fields", {})
        order_name = fields.get("Order Name")
        note = str(fields.get("Notes", ""))
        if order_name and note.startswith(SYNC_EXCLUSION_NOTE_PREFIX):
            excluded.add(order_name)
    return excluded


def build_sync_plan(
    orders,
    existing,
    reporting,
    *,
    cutoff_date,
    network_code=None,
    advertiser_resolver,
    excluded_order_names=(),
    excluded_order_ids=(),
):
    """Build and validate every create/update before the caller writes anything."""
    plan = []
    seen_ids = set()
    excluded_order_names = (
        set(excluded_order_names) | set(SYNC_EXCLUDED_ORDER_NAMES)
    )
    excluded_order_ids = {str(order_id) for order_id in excluded_order_ids}

    for order in orders:
        if getattr(order, "archived", False):
            continue

        display_name = getattr(order, "display_name", None)
        if display_name in excluded_order_names:
            continue

        start_time = getattr(order, "start_time", None)
        if start_time is None:
            raise SyncSafetyError(
                "GAM order is missing its start time; refusing to sync."
            )
        if start_time < cutoff_date:
            continue

        order_id = extract_order_id(order, network_code)
        if order_id in seen_ids:
            raise SyncSafetyError(
                f"Duplicate GAM Order ID {order_id} in the source response; "
                "refusing to sync."
            )
        seen_ids.add(order_id)

        if order_id in excluded_order_ids:
            continue

        end_time = getattr(order, "end_time", None)
        if end_time is None:
            raise SyncSafetyError(
                f"GAM order {order_id} is missing its end time; refusing to sync."
            )

        if not display_name:
            raise SyncSafetyError(
                f"GAM order {order_id} is missing its display name; refusing to sync."
            )

        advertiser_name = advertiser_resolver(
            getattr(order, "advertiser", None)
        )
        report_data = reporting.get(
            order_id,
            {"Site": [], "Impressions": 0, "Clicks": 0},
        )
        existing_fields = existing.get(order_id, {}).get("fields", {})
        report_sites = (
            report_data.get("Site")
            or existing_fields.get("Site", [])
        )
        fields = {
            "Advertiser": advertiser_name,
            "Order Name": display_name,
            "Placement": ["Rotational Media"],
            "GAM Order ID": order_id,
            "Date": start_time.strftime("%Y-%m-%d"),
            "End date": end_time.strftime("%Y-%m-%d"),
            "Campaign Link": (
                "https://admanager.google.com/5391017"
                f"#delivery/orders/{order_id}"
            ),
            "Site": report_sites,
            "Impressions": report_data["Impressions"],
            "Total Clicks": report_data["Clicks"],
        }

        if order_id in existing:
            plan.append(("update", existing[order_id]["id"], order_id, fields))
        else:
            plan.append(("create", None, order_id, fields))

    return plan


def execute_sync_plan(plan, *, apply, create_campaign, update_campaign):
    """Print a dry-run plan by default; only call writers when explicitly enabled."""
    counts = {"create": 0, "update": 0}
    for action, _record_id, order_id, _fields in plan:
        counts[action] += 1
        print(f"{'Would ' if not apply else ''}{action.title()} Order {order_id}")

    print(
        f"{'Dry run' if not apply else 'Apply'} complete: "
        f"{counts['create']} creates, {counts['update']} updates."
    )

    if not apply:
        return counts

    for action, record_id, _order_id, fields in plan:
        if action == "update":
            update_campaign(record_id, fields)
        else:
            create_campaign(fields)
    return counts
