import json
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import UUID

from scripts.network_knowledge_projection import project_network_profiles


FACT_ID = "00000000-0000-4000-8000-000000000001"
CLASS_ID = "00000000-0000-4000-8000-000000000002"
MECHANISM = "00000000-0000-4000-8000-000000000003"
KEY_ID = "00000000-0000-4000-8000-000000000004"
FIRST_OP = "00000000-0000-4000-8000-000000000005"
SECOND_OP = "00000000-0000-4000-8000-000000000006"
VARIANT = "00000000-0000-4000-8000-000000000007"
OTHER_VARIANT = "00000000-0000-4000-8000-000000000008"
CLASS_FACT_ID = "00000000-0000-4000-8000-000000000009"
OTHER_CLASS_FACT_ID = "00000000-0000-4000-8000-00000000000a"
SOURCE_IDS = (
    "00000000-0000-4000-8000-000000000011",
    "00000000-0000-4000-8000-000000000012",
    "00000000-0000-4000-8000-000000000013",
)
EXCLUDED = "00000000-0000-4000-8000-000000000099"


def expected_profile():
    return {
        "signature": {"transport": "cellular", "operator": "00101"},
        "facts": [
            {"id": FACT_ID, "mechanism": MECHANISM, "scope": {"kind": "network"},
             "params": {}, "for": 4, "against": 1},
            {"id": CLASS_FACT_ID, "mechanism": MECHANISM, "scope": {"kind": "class", "value": CLASS_ID},
             "params": {"variant": VARIANT}, "for": 3, "against": 0},
            {"id": OTHER_CLASS_FACT_ID, "mechanism": MECHANISM, "scope": {"kind": "class", "value": CLASS_ID},
             "params": {"variant": OTHER_VARIANT}, "for": 2, "against": 0},
        ],
        "measures": [
            {"key": {"kind": "name", "id": KEY_ID}, "operations": [
                {"name": SECOND_OP, "params": {"variant": VARIANT}},
                {"name": FIRST_OP, "params": {}},
            ]},
        ],
    }


def expected_projection():
    profile = expected_profile()
    for fact, source_id in zip(profile["facts"], SOURCE_IDS, strict=True):
        fact["sourceId"] = source_id
    return profile


class NetworkKnowledgeProjectionTest(unittest.TestCase):
    def test_allowed_profile_survives_json_round_trip(self):
        source = {"profiles": [expected_profile(), {
            "signature": {"transport": "wifi"}, "facts": [], "measures": [],
        }]}
        projected = project_network_profiles(source)
        self.assertEqual({"profiles": [expected_projection(), source["profiles"][1]]},
                         json.loads(json.dumps(projected)))
        self.assertEqual({"profiles": []}, project_network_profiles({"profiles": []}))

    def test_injected_fields_are_excluded_at_every_level(self):
        # Каждый уровень проверяется отдельно, чтобы обнаружить локальный проброс объектов.
        injections = (
            ((), ("settings", "appRules", "resourceLists", "overrides", "consents", "logs", "resets")),
            (("profiles", 0), ("changes", "lastSeen", "resets", "overrides")),
            (("profiles", 0, "signature"),
             ("hash", "gatewayHash", "wifiGateway", "externalIp", "dnsServers",
              "bssid", "ssid", "privateDns", "deviceId", "proxy", "unknown")),
            (("profiles", 0, "facts", 1), ("package", "epoch", "logs", "consents", "imported", "sourceId")),
            (("profiles", 0, "facts", 1, "scope"), ("app", "address", "unknown")),
            (("profiles", 0, "facts", 1, "params"), ("address", "settings", "unknown")),
            (("profiles", 0, "measures", 0), ("reserve", "overrides", "appRules", "reason")),
            (("profiles", 0, "measures", 0, "key"), ("resource", "address", "package")),
            (("profiles", 0, "measures", 0, "operations", 0), ("logs", "consents", "address")),
            (("profiles", 0, "measures", 0, "operations", 0, "params"),
             ("externalIp", "app", "unknown")),
        )
        expected = {"profiles": [expected_projection()]}
        for path, fields in injections:
            for field in fields:
                with self.subTest(path=path, field=field):
                    source = {"profiles": [expected_profile()]}
                    node = source
                    for part in path:
                        node = node[part]
                    node[field] = {"nested": [{"value": EXCLUDED}]}
                    before = deepcopy(source)
                    projected = project_network_profiles(source)
                    self.assertEqual(expected, projected)
                    self.assertNotIn(EXCLUDED, json.dumps(projected))
                    self.assertEqual(before, source)

    def test_non_shareable_facts_keys_and_wifi_identity_are_excluded(self):
        profile = expected_profile()
        profile["signature"] = {"transport": "wifi", "operator": "00101",
                                "id": EXCLUDED, "wifiGateway": EXCLUDED, "externalIp": EXCLUDED}
        profile["facts"][0]["scope"]["value"] = EXCLUDED
        profile["facts"].extend({"scope": {"kind": kind, "value": EXCLUDED}}
                                for kind in ("key", "app", "address", "prefix", "future"))
        profile["measures"].extend({"key": {"kind": kind, "id": EXCLUDED}}
                                   for kind in ("address", "prefix", "app", "future"))
        expected = expected_projection()
        expected["signature"] = {"transport": "wifi"}
        self.assertEqual({"profiles": [expected]}, project_network_profiles({"profiles": [profile]}))

    def test_untyped_content_cannot_occupy_an_allowed_leaf(self):
        cases = (
            (("signature", "transport"), EXCLUDED),
            (("signature", "operator"), {"consent": EXCLUDED}),
            (("signature", "operator"), "192.0.2.1"),
            (("facts", 0, "mechanism"), "192.0.2.1"),
            (("facts", 1, "scope", "value"), "example.invalid"),
            (("facts", 1, "params", "variant"), {"address": EXCLUDED}),
            (("facts", 1, "for"), True),
            (("facts", 1, "against"), -1),
            (("measures", 0, "key", "id"), ["example.invalid"]),
            (("measures", 0, "operations", 0, "params", "variant"), {"logs": EXCLUDED}),
        )
        for path, value in cases:
            with self.subTest(path=path):
                profile = expected_profile()
                node = profile
                for part in path[:-1]:
                    node = node[part]
                node[path[-1]] = value
                with self.assertRaises(ValueError) as failure:
                    project_network_profiles({"profiles": [profile]})
                self.assertNotIn(EXCLUDED, str(failure.exception))

    def test_result_owns_nested_structures(self):
        source = {"profiles": [expected_profile()]}
        projected = project_network_profiles(source)
        source["profiles"][0]["measures"][0]["operations"][0]["params"]["variant"] = EXCLUDED
        self.assertEqual({"profiles": [expected_projection()]}, projected)

    def test_address_derived_uuid_cannot_occupy_registered_fields(self):
        # Значение из отрицательного контроля ревьюера с IPv4 из TEST-NET-1.
        foreign = "c0000201-0000-4000-8000-000000000099"
        self.assertEqual(4, UUID(foreign).version)
        cases = (
            (("facts", 0, "id"), foreign),
            (("facts", 0, "mechanism"), foreign),
            (("facts", 1, "scope", "value"), foreign),
            (("facts", 1, "params", "variant"), foreign),
            (("measures", 0, "key", "id"), foreign),
            (("measures", 0, "operations", 0, "name"), foreign),
            (("measures", 0, "operations", 0, "params", "variant"), foreign),
            (("facts", 1, "params", "variant"), CLASS_ID),
            (("measures", 0, "operations", 0, "params", "variant"), OTHER_VARIANT),
        )
        for path, value in cases:
            with self.subTest(path=path, value=value):
                profile = expected_profile()
                node = profile
                for part in path[:-1]:
                    node = node[part]
                node[path[-1]] = value
                with self.assertRaises(ValueError) as failure:
                    project_network_profiles({"profiles": [profile], "settings": {"token": foreign}})
                self.assertNotIn(foreign, str(failure.exception))

    def test_confirmation_dates_and_source_ids_survive_reexport(self):
        profile = expected_profile()
        first, second = profile["facts"][1:]
        first["confirmedAt"] = datetime(2026, 11, 24, 16, 45, 0, 100, tzinfo=timezone.utc)
        second["confirmedAt"] = datetime(2026, 11, 24, 20, 45, tzinfo=timezone(timedelta(hours=3)))
        second["params"] = deepcopy(first["params"])
        snapshot = {"profiles": [profile]}

        projected = json.loads(json.dumps(project_network_profiles(snapshot)))
        unconfirmed, older, newer = projected["profiles"][0]["facts"]
        self.assertNotIn("confirmedAt", unconfirmed)
        self.assertEqual("2026-11-24T16:45:00.000100Z", older.get("confirmedAt"))
        self.assertEqual("2026-11-24T17:45:00Z", newer.get("confirmedAt"))
        self.assertLess(datetime.fromisoformat(older["confirmedAt"]),
                        datetime.fromisoformat(newer["confirmedAt"]))
        self.assertEqual(older["params"], newer["params"])
        self.assertEqual(SOURCE_IDS, tuple(fact["sourceId"] for fact in (unconfirmed, older, newer)))
        reordered = deepcopy(snapshot)
        reordered["profiles"][0]["facts"].reverse()
        reordered["profiles"][0]["facts"][0]["for"] += 1
        replayed = project_network_profiles(reordered)["profiles"][0]["facts"]
        self.assertEqual({fact["id"]: fact["sourceId"] for fact in (unconfirmed, older, newer)},
                         {fact["id"]: fact["sourceId"] for fact in replayed})

    def test_confirmation_date_rejects_untyped_values(self):
        values = (
            EXCLUDED,
            "2026-11-24T16:45:00Z",
            {"address": EXCLUDED},
            1795538700,
            datetime(2026, 11, 24, 16, 45),
            datetime.min.replace(tzinfo=timezone(timedelta(hours=3))),
        )
        for value in values:
            with self.subTest(value=value):
                profile = expected_profile()
                profile["facts"][1]["confirmedAt"] = value
                with self.assertRaisesRegex(ValueError, "confirmedAt") as failure:
                    project_network_profiles({"profiles": [profile]})
                self.assertNotIn(EXCLUDED, str(failure.exception))


if __name__ == "__main__":
    unittest.main()
