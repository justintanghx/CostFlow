"""Guard the door-less project whitelist in the (frozen) legacy transformer.

``get_door`` produces 流程VBA分析项目地址 (=sw_project_addr). Door-less street
names survive only if they're in its ``noNumWhitelist``. "N Capitol" / "North
Capitol" were missing, so e.g. "1.5 day at N Capitol" silently dropped the
project. These tests pin the fix and the existing whitelist behaviour.
"""

from costflow.integrations.legacy_lark_ramp_transformer import get_door


def _tokens(text):
    return [t.strip() for t in get_door(text).split("|") if t.strip()]


def test_door_less_n_capitol_is_kept():
    assert get_door("1 day at N Capitol") == "N Capitol"
    assert get_door("1 day at North Capitol") == "North Capitol"


def test_n_capitol_kept_inside_multi_project_detail():
    s = (
        "4 days at 236|2 days at 701|1.5 day at N Capitol|0.5 day at 931|"
        "0.5 day at 10050|0.5 day at 761|1 day at 850 Villa Ave"
    )
    toks = _tokens(s)
    assert "N Capitol" in toks
    # The previously-extracted projects must still be present.
    for expected in ["236", "701", "931", "10050", "761", "850 Villa Ave"]:
        assert expected in toks


def test_existing_whitelist_and_numbered_forms_still_work():
    # Regression: the pre-existing door-less whitelist entries are unchanged…
    assert get_door("1 day at westmont") == "westmont"
    assert get_door("1 day at ncc") == "ncc"
    # …and numbered N Capitol forms (which already worked) keep working.
    assert "N Capitol Lot 3" in _tokens("1.5 day at N Capitol Lot 3")
