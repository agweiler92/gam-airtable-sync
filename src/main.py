import os

from sync_orders import sync_orders


mode = os.getenv("GAM_AIRTABLE_SYNC_MODE", "dry-run").strip().lower()
if mode not in {"dry-run", "apply"}:
    raise ValueError(
        "GAM_AIRTABLE_SYNC_MODE must be 'dry-run' or 'apply'; "
        "refusing to run."
    )

print("Starting Google Ad Manager Sync...")
sync_orders(apply=(mode == "apply"))
print("Done!")
