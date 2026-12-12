from costflow.services.supplier_variants import SupplierVariants


def catalog(*official, observations=()):
    return SupplierVariants(
        [
            {"vendor_id": name, "vendor_name": name, "is_supplemental": name in observations}
            for name in (*official, *observations)
        ]
    )


def test_merchant_variants_are_bound_by_a_complete_directory():
    index = catalog(
        "Outlet Building Materials",
        "Vista Recycling",
        "Matrix Door Specialist",
        "G&K",
        "Main Depot",
        "Santa Rita Supply",
        "River Construction (Alex Li)",
        observations=("Outlet Bld", "Vista Recyling", "Main Depo", "River Construction"),
    )
    assert index.target("Outlet Bld") == "Outlet Building Materials"
    assert index.target("Vista Recyling") == "Vista Recycling"
    assert index.target("Main Depo") == "Main Depot"
    assert index.target("G&K Contract Management Team") == "G&K"
    assert index.target("River Construction") == "River Construction (Alex Li)"


def test_merchant_variants_keep_different_identities_separate():
    index = catalog(
        "Plaza Lumber",
        "Plaza Construction",
        "Retail Outlet",
        "Alpha Plumbing LLC",
        "Quality Insulation (Don't Use)",
        "San Jose Supply",
        observations=("Plaza", "Quality Insulation", "Alpha Plumbing Inc."),
    )
    for raw in (
        "Plaza",
        "Alpha Plumbing Inc.",
        "Quality Insulation",
        "Retail Outlet / John Smith",
        "Retail Outlet 55",
        "City of San Jose",
        "San Jose",
    ):
        assert not index.target(raw), raw


def test_attested_merchant_extensions_preserve_competing_recipients():
    index = catalog(
        "Sunny Dumpster",
        "A&Z Construction Innovation",
        "Lake Trading",
        observations=("Sunny Dumster 99", "Sunny Dumpster 99"),
    )
    assert index.target("Sunny Dumster 99") == "Sunny Dumpster"
    assert index.target("Sunny Dumpster 66") == ""
    assert index.target("A&Z Innovations") == "A&Z Construction Innovation"
    assert index.target("Lake Trading / Other Company") == ""
