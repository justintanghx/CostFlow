"""Bug ②: strict post-filter that drops the phantom "D STREET" project token the
frozen transformer leaves when a bare number N is a prefix of a longer door L on
the same street (str(N)+str(D)==str(L)). The filter must NOT touch genuine
projects."""

from costflow.integrations.source_ingestion import drop_prefix_phantom_projects as f


def test_removes_prefix_phantom_token():
    assert (
        f("1585 | 374 s | 15851 Izorah way | 906 | 867 | 761 | 1 Izorah way")
        == "1585 | 374 s | 15851 Izorah way | 906 | 867 | 761"
    )
    # Minimal reproduction.
    assert f("1585 | 15851 Izorah way | 1 Izorah way") == "1585 | 15851 Izorah way"


def test_no_false_positives():
    keep = [
        "236 | 701 | N Capitol | 931",
        "1 Main St | 151 Main St",  # "15" is not a bare-number token → keep
        "1585 | 15851 Oak | 1 Maple",  # different street → keep
        "1 Izorah way | 15 Izorah way",  # no bare "1" number token → keep
        "15851 Izorah way",
        "1 Izorah way",
        "850 Villa Ave",
        "",
    ]
    for s in keep:
        assert f(s) == s, s
