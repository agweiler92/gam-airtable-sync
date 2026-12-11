import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sync_safety import (  # noqa: E402
    SyncSafetyError,
    build_sync_plan,
    excluded_order_names,
    execute_sync_plan,
    extract_order_id,
    index_existing_records,
)


CUTOFF = datetime(2026, 1, 1, tzinfo=timezone.utc)


def make_order(order_id, **overrides):
    values = {
        "name": f"networks/5391017/orders/{order_id}",
        "order_id": 0,  # Deprecated SDK property must not be used.
        "archived": False,
        "start_time": datetime(2026, 6, 1, tzinfo=timezone.utc),
        "end_time": datetime(2026, 6, 14, tzinfo=timezone.utc),
        "display_name": f"Campaign {order_id}",
        "advertiser": "networks/5391017/companies/77",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class OrderIdentityTests(unittest.TestCase):
    def test_extracts_id_from_resource_name_not_deprecated_property(self):
        self.assertEqual(extract_order_id(make_order("12345")), "12345")

    def test_rejects_missing_or_invalid_resource_name(self):
        with self.assertRaisesRegex(SyncSafetyError, "resource name"):
            extract_order_id(make_order("123", name=""))
        with self.assertRaises(SyncSafetyError):
            extract_order_id(make_order("123", name="networks/5391017/orders/0"))

    def test_rejects_wrong_network(self):
        with self.assertRaisesRegex(SyncSafetyError, "expected 5391017"):
            extract_order_id(
                make_order("123", name="networks/888/orders/123"),
                expected_network_code="5391017",
            )


class AirtableIndexTests(unittest.TestCase):
    def test_ignores_blank_keys_and_preserves_valid_records(self):
        records = [
            {"id": "rec_blank", "fields": {"GAM Order ID": " "}},
            {"id": "rec_1", "fields": {"GAM Order ID": 123.0}},
        ]
        self.assertEqual(index_existing_records(records), {"123": records[1]})

    def test_reads_only_user_confirmed_exclusions(self):
        records = [
            {"fields": {"Order Name": "UT | December 2026", "Notes": "Excluded from GAM sync per user confirmation: no longer running in GAM."}},
            {"fields": {"Order Name": "Duplicate campaign", "Notes": "Duplicate zero-ID GAM sync row; canonical record rec123."}},
        ]
        self.assertEqual(excluded_order_names(records), {"UT | December 2026"})

    def test_rejects_zero_malformed_and_duplicate_keys(self):
        for bad_value in (0, 0.0, "0", "abc", -1, 12.5, True):
            with self.subTest(bad_value=bad_value):
                with self.assertRaisesRegex(SyncSafetyError, "Airtable GAM Order ID"):
                    index_existing_records(
                        [{"id": "rec_bad", "fields": {"GAM Order ID": bad_value}}]
                    )

        with self.assertRaisesRegex(SyncSafetyError, "Duplicate Airtable"):
            index_existing_records(
                [
                    {"id": "rec_1", "fields": {"GAM Order ID": "123"}},
                    {"id": "rec_2", "fields": {"GAM Order ID": 123}},
                ]
            )


class PlanAndWriteGateTests(unittest.TestCase):
    def plan(
        self,
        orders,
        excluded_order_names=(),
        excluded_order_ids=(),
        existing=None,
        reporting=None,
    ):
        return build_sync_plan(
            orders,
            existing or {},
            reporting or {},
            cutoff_date=CUTOFF,
            network_code="5391017",
            advertiser_resolver=lambda _resource: "Example Advertiser",
            excluded_order_names=excluded_order_names,
            excluded_order_ids=excluded_order_ids,
        )

    def test_plans_create_using_resource_id_and_preserves_report_defaults(self):
        plan = self.plan([make_order("12345")])
        self.assertEqual(len(plan), 1)
        action, record_id, order_id, fields = plan[0]
        self.assertEqual((action, record_id, order_id), ("create", None, "12345"))
        self.assertEqual(fields["GAM Order ID"], "12345")
        self.assertEqual(fields["Impressions"], 0)
        self.assertEqual(fields["Total Clicks"], 0)

    def test_preserves_existing_site_when_order_is_absent_from_report(self):
        plan = self.plan(
            [make_order("12345")],
            existing={
                "12345": {
                    "id": "rec_1",
                    "fields": {"Site": ["The Oaklandside"]},
                }
            },
        )
        self.assertEqual(plan[0][3]["Site"], ["The Oaklandside"])

    def test_skips_user_excluded_order_ids(self):
        plan = self.plan(
            [make_order("4061695160"), make_order("4153988302")],
            excluded_order_ids={"4061695160", "4153988302"},
        )
        self.assertEqual(plan, [])

    def test_skips_static_user_excluded_order_names_without_notes(self):
        plan = self.plan(
            [
                make_order("4274856713", display_name="UT | December 2026"),
                make_order("4274545913", display_name="VR | December 2026"),
            ]
        )
        self.assertEqual(plan, [])

    def test_rejects_duplicate_source_ids_before_returning_plan(self):
        with self.assertRaisesRegex(SyncSafetyError, "Duplicate GAM Order ID"):
            self.plan([make_order("123"), make_order("123")])

    def test_rejects_missing_id_before_returning_plan(self):
        with self.assertRaises(SyncSafetyError):
            self.plan([make_order("123", name=None)])

    def test_skips_user_excluded_order_names(self):
        plan = self.plan(
            [make_order("123", display_name="UT | December 2026")],
            excluded_order_names={"UT | December 2026"},
        )
        self.assertEqual(plan, [])

    def test_dry_run_does_not_call_airtable_writers(self):
        calls = []
        counts = execute_sync_plan(
            [("create", None, "123", {"GAM Order ID": "123"})],
            apply=False,
            create_campaign=lambda fields: calls.append(("create", fields)),
            update_campaign=lambda record_id, fields: calls.append(
                ("update", record_id, fields)
            ),
        )
        self.assertEqual(counts, {"create": 1, "update": 0})
        self.assertEqual(calls, [])

    def test_apply_dispatches_only_preflighted_operations(self):
        calls = []
        plan = [
            ("update", "rec_1", "123", {"GAM Order ID": "123"}),
            ("create", None, "456", {"GAM Order ID": "456"}),
        ]
        execute_sync_plan(
            plan,
            apply=True,
            create_campaign=lambda fields: calls.append(("create", fields["GAM Order ID"])),
            update_campaign=lambda record_id, fields: calls.append(
                ("update", record_id, fields["GAM Order ID"])
            ),
        )
        self.assertEqual(calls, [("update", "rec_1", "123"), ("create", "456")])


if __name__ == "__main__":
    unittest.main()
