import unittest
from types import SimpleNamespace

from costflow.integrations import sfh_contract_mapping as m
from costflow.project_map import expanded_address_cores, normalize_address_core


def rr(pid, state="confirmed"):
    return SimpleNamespace(project_id=pid, project_name=pid, state=state)


def resolver(mapping):
    return SimpleNamespace(resolve_token=lambda t: mapping.get(t, rr("raw:" + t, "unmatched")))


class Tests(unittest.TestCase):
    def test_unique_master_from_alias(self):
        v = m.source_project_resolutions("365 E Iowa Ave", resolver({"365 iowa ave": rr("S0158")}))
        self.assertEqual(len(v), 1)
        self.assertEqual(v[0][1].project_id, "S0158")

    def test_full_raw_stable(self):
        v = m.source_project_resolutions("900 San Tomas Aquino RD", resolver({}))
        self.assertEqual(
            v[0][1].project_id, "raw:" + normalize_address_core("900 San Tomas Aquino RD")
        )

    def test_conflicting_real_masters(self):
        v = m.source_project_resolutions(
            "365 E Iowa Ave", resolver({"365 e iowa ave": rr("A"), "365 iowa ave": rr("B")})
        )
        self.assertEqual(v, [("365 E Iowa Ave", None)])

    def test_ignored(self):
        v = m.source_project_resolutions(
            "365 E Iowa Ave",
            resolver({"365 e iowa ave": rr("", "ignored"), "365 iowa ave": rr("B")}),
        )
        self.assertIsNone(v[0][1])

    def test_true_multi_parent(self):
        t = "123 & 125 Moreland Ave"
        r = resolver({x: rr("PARENT") for x in expanded_address_cores(t)})
        v = m.source_project_resolutions(t, r)
        self.assertEqual(len(v), len(expanded_address_cores(t)))
        self.assertEqual({z.project_id for _, z in v}, {"PARENT"})

    def test_unknown_component_retained(self):
        t = "100 Oak St & 200 Unknown St"
        v = m.source_project_resolutions(t, resolver({"100 oak st": rr("A")}))
        self.assertGreater(len(v), 1)
        self.assertTrue(any(z.project_id.startswith("raw:") for _, z in v))

    def test_same_door_other_street_not_one(self):
        t = "100 Oak St & 100 Pine St"
        v = m.source_project_resolutions(t, resolver({}))
        self.assertGreater(len(v), 1)

    def test_omitted_door_conjunction_not_single(self):
        for token in ["100 Oak St and Pine St", "100 Oak St or Pine St", "100 Oak St Pine St"]:
            self.assertFalse(m._single_source_address(token))
            v = m.source_project_resolutions(token, resolver({}))
            variants = expanded_address_cores(token)
            expected = variants if len(variants) > 1 else [token]
            self.assertEqual([p for p, _ in v], expected)


    def test_original_single_probe_raw_identity_unchanged(self):
        token = "20860 McClellan Rd"
        self.assertEqual(len(expanded_address_cores(token)), 1)
        value = m.source_project_resolutions(token, resolver({}))
        self.assertEqual(value[0][0], token)
        self.assertEqual(value[0][1].project_id, "raw:" + token)


if __name__ == "__main__":
    unittest.main()
