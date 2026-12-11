from datetime import datetime, timezone

from orders import list_orders
from companies import get_advertiser_name
from reporting import get_order_reporting

from airtable_client import (
    load_existing_orders,
    create_campaign,
    update_campaign,
)
from sync_safety import (
    SYNC_EXCLUDED_ORDER_IDS,
    build_sync_plan,
    execute_sync_plan,
)


CUTOFF_DATE = datetime(
    2026,
    1,
    1,
    tzinfo=timezone.utc,
)


def sync_orders(*, apply=False):
    """Read and preflight the complete sync before any Airtable writes."""
    existing, excluded_order_names = load_existing_orders()

    print("Loading Google Ad Manager reporting data...")
    reporting = get_order_reporting()
    print(f"Loaded reporting data for {len(reporting)} orders.")

    orders = list_orders()
    print(f"Found {len(orders)} Google Ad Manager orders.")

    # Resolve all IDs, advertisers, and record payloads before the first write.
    plan = build_sync_plan(
        orders,
        existing,
        reporting,
        cutoff_date=CUTOFF_DATE,
        network_code="5391017",
        advertiser_resolver=get_advertiser_name,
        excluded_order_names=excluded_order_names,
        excluded_order_ids=SYNC_EXCLUDED_ORDER_IDS,
    )

    return execute_sync_plan(
        plan,
        apply=apply,
        create_campaign=create_campaign,
        update_campaign=update_campaign,
    )
