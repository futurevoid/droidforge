"""P10 / P11 / P13 - blast radius: a command that also flips something undeclared is caught, the plan stops
after that batch (later batches are never sent) and an undo/revert plan is offered (R-11.8)."""

from __future__ import annotations

from typing import List

import pytest

from droidforge.adb.sim import IME_GBOARD, FakePhone
from droidforge.engine import executor
from tests.helpers import TELEMETRY, disable_plan, yes


def writes_in(phone: FakePhone, start: int = 0) -> List[str]:
    from tests.helpers import WRITE_PREFIXES
    return [c for c in phone.log[start:] if c.startswith(WRITE_PREFIXES)]


# ---------------------------------------------------------------- (c) undeclared side effect
def test_side_effect_caught_and_plan_stops_after_that_batch(sim, phone: FakePhone) -> None:
    pkgs = TELEMETRY[:10]
    phone.side_effects[rf"disable-user --user 0 {pkgs[1]}$"] = \
        lambda ph: ph.settings["global"].__setitem__("private_dns_mode", "hostname")
    rep = executor.run(disable_plan(pkgs), sim, yes)
    assert rep.status == "stopped" and rep.batches_run == 1 and rep.batches_total == 2
    assert [str(c) for c in rep.undeclared] == ["setting:global:private_dns_mode: off -> hostname"]
    assert len(rep.results) == 5
    for p in pkgs[5:]:
        assert phone.packages[p].enabled, "batch 2 must not be sent"
    # the undo offer reverts the plan and the (allowlisted) undeclared change
    cmds = [s.cmd for s in rep.undo_plan.steps]
    assert cmds[:5] == [f"pm enable --user 0 {p}" for p in reversed(pkgs[:5])]
    assert "settings put global private_dns_mode off" in cmds


def test_undeclared_display_change_cannot_be_auto_reverted(sim, phone: FakePhone) -> None:
    p = TELEMETRY[0]
    phone.side_effects[rf"disable-user --user 0 {p}$"] = \
        lambda ph: ph.settings["system"].__setitem__("font_scale", "1.3")
    rep = executor.run(disable_plan([p]), sim, yes)
    assert rep.status == "stopped"
    assert all("font_scale" not in s.cmd for s in rep.undo_plan.steps)  # P9b: never written, not even to repair
    assert any("Reset all settings" in n for n in rep.undo_plan.notes)
    assert any(r.probe == "font_scale" for r in rep.regressions)


# ---------------------------------------------------------------- (d) break_ui mid-plan
def test_break_ui_at_step_3_of_12_stops_before_batch_2(sim, phone: FakePhone) -> None:
    pkgs = TELEMETRY[:12]
    phone.side_effects[rf"disable-user --user 0 {pkgs[2]}$"] = lambda ph: ph.break_ui()
    n0 = len(phone.log)
    rep = executor.run(disable_plan(pkgs), sim, yes)
    assert rep.status == "stopped" and rep.batches_run == 1 and rep.batches_total == 3
    names = {r.probe for r in rep.regressions}
    assert {"settings_home", "permission_ui", "permission_monitoring"} <= names
    sent = writes_in(phone, n0)
    assert sent == [f"pm disable-user --user 0 {p}" for p in pkgs[:5]]
    assert rep.advice[0].startswith("1) If the 'Disable permission monitoring'")


SIDE_EFFECTS = {
    "another package disabled": (lambda ph: setattr(ph.packages["com.whatsapp"], "enabled", False),
                                 "pkg:com.whatsapp:enabled"),
    "app locale changed": (lambda ph: setattr(ph.packages["com.whatsapp"], "locales", "en-US"),
                           "applocale:com.whatsapp"),
    "IME enabled": (lambda ph: ph.imes.__setitem__(IME_GBOARD, True), f"ime:enabled:{IME_GBOARD}"),
    "system package removed": (lambda ph: setattr(ph.packages["com.coloros.weather.service"], "user0", False),
                               "pkg:com.coloros.weather.service:installed"),
    "secure setting added": (lambda ph: ph.settings["secure"].__setitem__("some_rom_key", "1"),
                             "setting:secure:some_rom_key"),
    "density changed": (lambda ph: setattr(ph.config, "density", 400), "config:density"),
}


@pytest.mark.parametrize("name", sorted(SIDE_EFFECTS))
def test_every_kind_of_side_effect_is_caught(name: str, sim, phone: FakePhone) -> None:
    mutate, key = SIDE_EFFECTS[name]
    phone.side_effects[rf"disable-user --user 0 {TELEMETRY[0]}$"] = mutate
    rep = executor.run(disable_plan(TELEMETRY[:6]), sim, yes)
    assert rep.status == "stopped" and rep.batches_run == 1
    assert key in {c.key for c in rep.undeclared}
    assert phone.packages[TELEMETRY[5]].enabled  # batch 2 never sent


def test_declared_changes_do_not_stop(sim, phone: FakePhone) -> None:
    rep = executor.run(disable_plan(TELEMETRY[:6]), sim, yes)
    assert rep.status == "done" and rep.batches_run == 2 and rep.undeclared == [] and rep.regressions == []


def test_side_effect_in_last_batch_still_offers_full_undo(sim, phone: FakePhone) -> None:
    initial = phone.clone().state()
    def hook(ph: FakePhone) -> None:
        ph.settings["global"]["package_verifier_enable"] = "0"
    phone.side_effects[rf"disable-user --user 0 {TELEMETRY[6]}$"] = hook
    rep = executor.run(disable_plan(TELEMETRY[:7]), sim, yes)
    assert rep.status == "stopped" and rep.batches_run == 2
    phone.side_effects.clear()
    assert executor.run(rep.undo_plan, sim, yes).status == "done"
    assert phone.state() == initial


def test_a_change_towards_healthy_never_stops_a_plan(sim, phone: FakePhone) -> None:
    """Fix it on a broken phone: when the undo heals the UI, that is a recovery, not an undeclared change."""
    phone.break_ui()
    phone.side_effects[rf"disable-user --user 0 {TELEMETRY[0]}$"] = lambda ph: ph.unbreak_ui()
    rep = executor.run(disable_plan(TELEMETRY[:1]), sim, yes)
    assert rep.status == "done", ([str(r) for r in rep.regressions], [str(c) for c in rep.undeclared])


def test_a_change_away_from_healthy_still_stops(sim, phone: FakePhone) -> None:
    phone.side_effects[rf"disable-user --user 0 {TELEMETRY[0]}$"] = lambda ph: setattr(ph.config, "density", 400)
    rep = executor.run(disable_plan(TELEMETRY[:1]), sim, yes)
    assert rep.status == "stopped" and "config:density" in {c.key for c in rep.undeclared}


# ---------------------------------------------------------------- owner decision: reviewed ignore-list
def test_volatile_keys_are_logged_not_a_stop(sim, phone: FakePhone) -> None:
    phone.side_effects[rf"disable-user --user 0 {TELEMETRY[0]}$"] = \
        lambda ph: ph.settings["system"].__setitem__("screen_brightness", "40")
    rep = executor.run(disable_plan(TELEMETRY[:1]), sim, yes)
    assert rep.status == "done" and [c.key for c in rep.ignored] == ["setting:system:screen_brightness"]


def test_volatile_list_never_contains_display_or_forbidden_keys() -> None:
    import re

    from droidforge.engine import guard
    from droidforge.engine.snapshot import VOLATILE_KEYS
    display = next(rx for rx, why in guard.FORBIDDEN if "P9b" in why and "settings" in rx)
    # Reviewed by name (2026-09-26): matches the display pattern only because of the word "colorful"; it is the
    # ColorOS wallpaper-engine clock (a timestamp that ticks every 60 s), not a display setting.
    reviewed_not_display = {"setting:global:colorful_engine_system_clock_time"}
    for key in VOLATILE_KEYS:
        kind, ns, name = key.split(":")
        assert kind == "setting"
        cmd = f"settings put {ns} {name} 1"
        if key not in reviewed_not_display:
            assert not re.search(display, cmd, re.I), f"{key} is a display/UI key (P9b) - never ignorable"
        for rx, why in guard.FORBIDDEN:
            if key in reviewed_not_display and rx == display:
                continue
            assert not re.search(rx, cmd, re.I), f"{key} matches Forbidden: {why}"


def test_change_in_another_profile_is_observed_and_caught(sim, phone: FakePhone) -> None:
    from droidforge.features import defaults
    role = "android.app.role.BROWSER"
    phone.add_profile(999, ["org.mozilla.fenix", "com.heytap.browser", "com.heytap.market"], {role: ["com.heytap.browser"]})
    # declared: the role + the Oppo browser in profile 999 -> observed as changed, nothing undeclared
    rep = executor.run(defaults.swap_plan(sim, "browser", True, user=999), sim, yes)
    assert rep.status == "done" and not rep.undeclared and all(r.effect == "changed" for r in rep.results)
    # undeclared: a command that also disables something else in that profile stops the plan
    phone.profiles[999]["disabled"] = []
    phone.profiles[999]["roles"][role] = ["com.heytap.browser"]
    phone.side_effects[r"cmd role add-role-holder --user 999 .*org\.mozilla\.fenix$"] = \
        lambda ph: ph.profiles[999].__setitem__("disabled", ["com.heytap.market"])
    rep = executor.run(defaults.swap_plan(sim, "browser", True, user=999), sim, yes)
    assert rep.status == "stopped" and {c.key for c in rep.undeclared} == {"userpkg:999:com.heytap.market:enabled"}
