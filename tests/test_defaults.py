"""P4.6: default-app swaps + roles (R-6.2)."""

from __future__ import annotations

import pytest

from droidforge.adb.sim import FakePhone
from droidforge.engine import executor
from droidforge.engine.plan import Confirmation
from droidforge.features import defaults
from tests.helpers import UAD_SAMPLE, yes

BROWSER = "android.app.role.BROWSER"


def test_browser_swap_and_undo(sim, phone: FakePhone) -> None:
    initial = phone.clone().state()
    plan = defaults.swap_plan(sim, "browser", disable_coloros=True, uad=UAD_SAMPLE)
    cmds = [s.cmd for s in plan.steps]
    assert cmds[0] == f"cmd role add-role-holder --user 0 {BROWSER} org.mozilla.fenix"
    assert plan.steps[0].undo == [f"cmd role add-role-holder --user 0 {BROWSER} com.heytap.browser"]
    assert "pm disable-user --user 0 com.heytap.browser" in cmds
    rep = executor.run(plan, sim, yes)
    assert rep.status == "done" and rep.results[0].verified and phone.roles[BROWSER] == ["org.mozilla.fenix"]
    from droidforge.engine import undo
    executor.run(undo.undo_plan(rep.results, "u"), sim, yes)
    assert phone.state() == initial


def test_sms_swap_warns_about_calls(sim, phone: FakePhone) -> None:
    phone.add("com.google.android.apps.messaging", system=False)
    plan = defaults.swap_plan(sim, "sms")
    assert plan.reboot_check and defaults.TELEPHONY_CHECK in plan.notes
    assert executor.run(plan, sim, yes).status == "done"
    assert phone.packages["com.android.mms"].enabled          # never disabled


def test_missing_target_opens_play(sim) -> None:
    plan = defaults.swap_plan(sim, "dialer")
    assert plan.steps[0].risk == "read" and "market://details?id=com.google.android.dialer" in plan.steps[0].cmd


def test_no_previous_holder_is_not_swapped(sim, phone: FakePhone) -> None:
    phone.roles[BROWSER] = []
    plan = defaults.swap_plan(sim, "browser")
    assert [s.risk for s in plan.steps] == ["read"] and "cannot offer an undo" in plan.notes[0]


def test_gallery_disable_needs_expert_tier_confirmation(sim, phone: FakePhone) -> None:
    plan = defaults.swap_plan(sim, "gallery", disable_coloros=True, uad=UAD_SAMPLE)
    assert plan.notes[0].startswith("Disabling the ColorOS gallery") and plan.typed == ["YES"]
    assert executor.run(plan, sim, lambda p: Confirmation(True, ["YES"])).status == "done"


def test_role_change_is_observed(sim, phone: FakePhone) -> None:
    from tests.helpers import disable_plan
    phone.side_effects[r"disable-user --user 0 com\.opos\.cs$"] = lambda ph: ph.roles.__setitem__(BROWSER, ["x"])
    rep = executor.run(disable_plan(["com.opos.cs"]), sim, yes)
    assert rep.status == "stopped" and f"role:{BROWSER}" in {c.key for c in rep.undeclared}


# ---------------------------------------------------------------- another profile (dual apps = user 999)
def _clone(phone: FakePhone, installed=("org.mozilla.fenix", "com.heytap.browser"), holder="com.heytap.browser") -> None:
    phone.add_profile(999, installed, {BROWSER: [holder]} if holder else {})


def test_profile_swap_sets_role_disables_oppo_browser_and_undoes(sim, phone: FakePhone) -> None:
    _clone(phone)
    initial = phone.clone().state()
    plan = defaults.swap_plan(sim, "browser", disable_coloros=True, user=999)
    cmds = [s.cmd for s in plan.steps]
    assert cmds == [f"cmd role add-role-holder --user 999 {BROWSER} org.mozilla.fenix",
                    "pm disable-user --user 999 com.heytap.browser"]
    assert plan.steps[0].undo == [f"cmd role add-role-holder --user 999 {BROWSER} com.heytap.browser"]
    assert plan.steps[1].undo == ["pm enable --user 999 com.heytap.browser"]
    rep = executor.run(plan, sim, yes)
    prof = phone.profiles[999]
    assert rep.status == "done" and prof["roles"][BROWSER] == ["org.mozilla.fenix"]
    assert prof["disabled"] == ["com.heytap.browser"]
    assert phone.roles[BROWSER] == ["com.heytap.browser"]          # the main profile is untouched
    assert phone.packages["com.heytap.browser"].enabled
    from droidforge.engine import undo
    executor.run(undo.undo_plan(rep.results, "u"), sim, yes)
    assert phone.state() == initial


def test_profile_swap_without_disable_only_sets_the_role(sim, phone: FakePhone) -> None:
    _clone(phone)
    plan = defaults.swap_plan(sim, "browser", user=999)
    assert [s.cmd for s in plan.steps] == [f"cmd role add-role-holder --user 999 {BROWSER} org.mozilla.fenix"]


def test_profile_swap_needs_the_browser_installed_there(sim, phone: FakePhone) -> None:
    _clone(phone, installed=["com.heytap.browser"])
    plan = defaults.swap_plan(sim, "browser", disable_coloros=True, user=999)
    assert not plan.steps and "not installed in profile 999" in plan.notes[0]


def test_profile_swap_already_default_and_already_disabled(sim, phone: FakePhone) -> None:
    _clone(phone, holder="org.mozilla.fenix")
    phone.profiles[999]["disabled"] = ["com.heytap.browser"]
    plan = defaults.swap_plan(sim, "browser", disable_coloros=True, user=999)
    assert not plan.steps
    assert any("already is the default in profile 999" in n for n in plan.notes)
    assert any("Already disabled in profile 999" in n for n in plan.notes)


def test_profile_swap_without_previous_holder_offers_no_unsafe_step(sim, phone: FakePhone) -> None:
    _clone(phone, holder="")
    plan = defaults.swap_plan(sim, "browser", user=999)
    assert not plan.steps and "cannot offer an undo" in plan.notes[0]


@pytest.mark.parametrize("function,user,note", [("sms", 999, "Only browser"), ("browser", 5, "10-9999"),
                                                ("browser", 10000, "10-9999")])
def test_profile_swap_refuses_other_functions_and_ids(sim, phone: FakePhone, function, user, note) -> None:
    _clone(phone)
    plan = defaults.swap_plan(sim, function, user=user)
    assert not plan.steps and note in plan.notes[0]


def test_unknown_profile_does_not_break_the_plan(sim, phone: FakePhone) -> None:
    plan = defaults.swap_plan(sim, "browser", user=998)       # no such profile: the read fails, nothing is sent
    assert not plan.steps


def test_profile_swap_never_touches_the_main_profile(sim, phone: FakePhone) -> None:
    _clone(phone)
    before_roles, before_pkgs = dict(phone.roles), {n: p.enabled for n, p in phone.packages.items()}
    assert executor.run(defaults.swap_plan(sim, "browser", True, user=999), sim, yes).status == "done"
    assert phone.roles == before_roles and {n: p.enabled for n, p in phone.packages.items()} == before_pkgs
