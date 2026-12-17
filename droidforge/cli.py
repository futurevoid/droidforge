"""Command-line entry point. No subcommand -> launch the TUI."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable, List, Optional, Sequence

from droidforge import __version__, config
from droidforge.engine.health import RESET_ALL_SETTINGS
from droidforge.engine.plan import Confirmation, Plan
from droidforge.log import LOG, ascii_safe, console_sink

if TYPE_CHECKING:  # pragma: no cover
    from droidforge.adb.device import Device
from droidforge.session import ConnectError, Session, open_session

# tests replace this to hand the CLI a prepared simulated phone
SESSION_FACTORY: Callable[..., Session] = open_session

def _host_factory(simulate: bool) -> "Device":
    from droidforge.adb.device import Device
    from droidforge.adb.real import RealBackend
    from droidforge.adb.sim import SimBackend
    return Device(SimBackend() if simulate else RealBackend(), None, log=LOG)


HOST_FACTORY: Callable[[bool], "Device"] = _host_factory

EXPERT_BANNER = ("!!! EXPERT MODE: locked packages (SystemUI, telephony, Play services, WebView, UI infrastructure, "
                 "current keyboard/launcher, UAD Unsafe) can be selected. One package per batch, type its full "
                 "name, health check after each, reboot check afterwards. !!!")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="droidforge",
        description="English-ify, debloat, de-ad and harden ColorOS-family Android phones over adb.",
    )
    p.add_argument("--version", action="version", version=f"droidforge {__version__}")
    p.add_argument("--simulate", action="store_true", help="run against the simulated ColorOS phone")
    p.add_argument("--serial", help="adb serial of the phone to use")
    p.add_argument("--dry-run", action="store_true", help="show and log plans without touching the phone (R-11.5)")
    p.add_argument("--expert", action="store_true",
                   help="expert mode: locked (critical) packages become selectable - one per batch, full package "
                        "name typed, health check and reboot check")
    lv = p.add_mutually_exclusive_group()
    lv.add_argument("-q", "--quiet", dest="verbosity", action="store_const", const=1, help="results only")
    lv.add_argument("-v", "--verbose", dest="verbosity", action="store_const", const=2,
                    help="commands, exit codes, timing, first 15 lines")
    lv.add_argument("--ultra", dest="verbosity", action="store_const", const=3, help="everything (default)")
    p.add_argument("-y", "--yes", action="store_true", help="skip the [y/N] prompt (typed strings still needed)")
    p.add_argument("--allow-locked", default="", metavar="PKG,PKG",
                   help="with --expert: these locked package names count as typed (P1); other typed strings are "
                        "still asked")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("doctor", help="read-only health and capability report (never changes the phone)")
    sub.add_parser("fix", help="breakage check vs the last healthy baseline; offers the repair plan (R-12.5)")
    up = sub.add_parser("update", help="check GitHub for a newer droidforge and upgrade it (pipx / AUR) (R-12.4)")
    up.add_argument("--check", action="store_true", help="only report whether an update exists")
    add_plan_commands(sub)
    return p


def add_plan_commands(sub: "argparse._SubParsersAction") -> None:
    """Every plan builder is reachable from the CLI (P4.10). Each prints the preview and asks (P1)."""
    d = sub.add_parser("debloat", help="disable / force / neuter / remove / enable / restore packages")
    d.add_argument("action", choices=["disable", "force", "neuter", "remove", "enable", "restore"])
    d.add_argument("packages", nargs="+")
    t = sub.add_parser("telemetry", help="kill telemetry (curated preset)")
    t.add_argument("--opt-in", action="store_true", help="also com.oplus.cosa")
    t.add_argument("--force", action="store_true", help="force-disable escalation")
    a = sub.add_parser("ads", help="remove ads / promos")
    a.add_argument("categories", nargs="*", default=["magazine", "push", "launcher", "feed"],
                   choices=["magazine", "push", "launcher", "feed"])
    h = sub.add_parser("hijack", help="stop the install hijack")
    h.add_argument("--lower-verification", action="store_true", help="also switch off adb install verification "
                   "(LOWERS PROTECTION)")
    h.add_argument("--no-store-notifications", action="store_true")
    n = sub.add_parser("dns", help="Private DNS (default AdGuard)")
    n.add_argument("provider", nargs="?", default="adguard")
    n.add_argument("--nextdns-id")
    n.add_argument("--host", help="custom DNS-over-TLS hostname (provider 'custom')")
    f = sub.add_parser("firewall", help="per-app internet block (chain 3)")
    f.add_argument("action", choices=["block", "unblock", "reapply"])
    f.add_argument("packages", nargs="*")
    i = sub.add_parser("install", help="install apps: APK files, a folder, an official download, or a Play page")
    i.add_argument("apks", nargs="*")
    i.add_argument("--folder")
    i.add_argument("--official", help="catalog key, e.g. firefox-nightly, shizuku")
    i.add_argument("--play", help="package whose Play Store page to open on the phone")
    w = sub.add_parser("swap", help="default-app swap (browser, sms, dialer, gallery, files, calendar, ...)")
    w.add_argument("function")
    w.add_argument("--disable-coloros", action="store_true")
    w.add_argument("--user", type=int, default=0, metavar="ID",
                   help="swap for one other profile (dual apps / second space, `pm list users`), e.g. 999; "
                        "browser only; default: the main profile")
    k = sub.add_parser("keepalive", help="keep picked apps alive in the background (no names: pick from a list)")
    k.add_argument("packages", nargs="*")
    kx = k.add_mutually_exclusive_group()
    kx.add_argument("--remove", action="store_true")
    kx.add_argument("--child-processes", action="store_true",
                    help="phone-wide, own plan: 'Disable child process restrictions' + unlimited phantom processes")
    kx.add_argument("--phone-wide", action="store_true",
                    help="phone-wide, own plan: the child-process switch and cap + the device_config sync lock, "
                         "cached-app cap 128 and the cached-app freezer off (reboot afterwards)")
    kx.add_argument("--phone-wide-undo", action="store_true",
                    help="one-click undo of every phone-wide keep-alive value droidforge set (reboot afterwards)")
    kx.add_argument("--why", action="store_true",
                    help="read-only: why the apps last died and what helps (no names: the kept-alive apps)")
    pp = sub.add_parser("powerperms", help="grant power permissions")
    pp.add_argument("--preset", nargs="*", default=[])
    pp.add_argument("--app")
    pp.add_argument("--perm", nargs="*", default=[],
                    choices=["WRITE_SECURE_SETTINGS", "READ_LOGS", "DUMP", "PACKAGE_USAGE_STATS"])
    lg = sub.add_parser("language", help="open Settings > Language, or per-app language for your own apps")
    lg.add_argument("action", choices=["open", "apps", "reset"])
    lg.add_argument("packages", nargs="*")
    lg.add_argument("--locales", default="en-US")
    kb = sub.add_parser("keyboard", help="Gboard / Chinese keyboards off / secure keyboard / Gboard languages")
    kb.add_argument("action", choices=["gboard", "chinese-off", "secure", "languages"])
    rg = sub.add_parser("region", help="open Regional preferences or Date & time")
    rg.add_argument("action", choices=["regional", "datetime"])
    sub.add_parser("reapply", help="re-apply the saved profile (after an OTA update)")
    ap = sub.add_parser("apply", help="apply an exported profile to this phone (previewed)")
    ap.add_argument("--profile", required=True)
    ex = sub.add_parser("export", help="export this phone's profile (without device identity)")
    ex.add_argument("--profile", required=True)
    il = sub.add_parser("import-legacy", help="apply the package keys of a legacy cnrom_state.json (previewed)")
    il.add_argument("path")
    sub.add_parser("history", help="list the history timeline")
    u = sub.add_parser("undo", help="undo history entries")
    u.add_argument("ids", nargs="+")
    rb = sub.add_parser("rollback", help="undo an entry and everything newer")
    rb.add_argument("id")
    sub.add_parser("uad-update", help="download the UAD-NG package list (about 1.6 MB, GitHub)")
    rp = sub.add_parser("report", help="write the HTML session report (R-11.4)")
    rp.add_argument("--audit", action="store_true", help="include the audit (permissions, signers, connections)")
    rp.add_argument("--since", default="", help="ISO time; default: all history")
    au = sub.add_parser("audit", help="read-only audit: perms / signers / net (--json for scripts)")
    au.add_argument("what", choices=["perms", "signers", "net"])
    au.add_argument("--json", action="store_true")
    au.add_argument("--all", action="store_true", help="include system apps / listening + loopback sockets")
    pr = sub.add_parser("pair", help="pair a phone over Wi-Fi (QR code, or --code IP:PORT CODE)")
    pr.add_argument("--code", nargs=2, metavar=("IP:PORT", "CODE"))
    pr.add_argument("--connect", metavar="IP:PORT", help="connect address after pairing with a code")
    pr.add_argument("--wait", type=float, default=120, help="seconds to wait for the phone to scan the QR code")


def preview_lines(plan: Plan) -> List[str]:
    out = [f"Plan: {plan.title}  ({len(plan.steps)} step(s), {len(plan.batches())} batch(es))"]
    for i, st in enumerate(plan.steps, 1):
        name = plan.names.get(st.pkg or "")
        out.append(f" {i:>2}. [{st.risk.upper()}] {st.label}" + (f'  -- app: "{name}"' if name else ""))
        out.append(f"       {'host' if st.host else 'adb shell'}: {st.cmd}")
        out += [f"       undo: {u}" for u in st.undo]
        out += [f"       then if refused: {fb.cmd}" for fb in st.fallbacks]
    out += [f" ! {n}" for n in plan.notes]
    return out


def cli_confirm(yes: bool, ask: Optional[Callable[[str], str]] = None,
                allow_locked: Sequence[str] = ()) -> Callable[[Plan], Confirmation]:
    """P1 for the CLI: print the exact commands and undo, ask [y/N] (--yes skips), ask for every typed string
    (locked package names listed in --allow-locked count as typed)."""
    def hook(plan: Plan) -> Confirmation:
        prompt = ask or input
        for line in preview_lines(plan):
            print(ascii_safe(line))
        typed = []
        locked_pkgs = {st.pkg for st in plan.steps if st.risk == "locked" and st.pkg}
        for t in plan.typed:
            if t in allow_locked and t in locked_pkgs:   # only locked package names, never other phrases
                typed.append(t)
                continue
            try:
                typed.append(prompt(f"Type exactly '{t}' to confirm: "))
            except EOFError:
                return Confirmation(False)
        if yes:
            return Confirmation(True, typed)
        try:
            answer = prompt("Run this plan? [y/N]: ").strip().lower()
        except EOFError:
            answer = ""
        return Confirmation(answer in ("y", "yes"), typed)
    return hook


def _setup_logging(verbosity: Optional[int]) -> config.Config:
    cfg = config.Config()
    LOG.verbosity = verbosity or cfg.get("verbosity", 3)
    LOG.debug_path = cfg.paths.debug_log
    return cfg


def cmd_doctor(s: Session) -> int:
    from droidforge.features import doctor
    rep = doctor.run(s.device, s.profile, s.history, backup_dir=config.paths().sub("backups"))
    for line in rep.lines():
        print(ascii_safe(line))
    return 0 if rep.healthy else 2


def run_tui(args: argparse.Namespace) -> int:
    from droidforge.tui.app import DroidforgeApp
    DroidforgeApp(simulate=args.simulate, serial=args.serial, expert=args.expert, dry_run=args.dry_run).run()
    return 0


def cmd_fix(s: Session, yes: bool) -> int:
    from droidforge.engine import executor
    from droidforge.features import fix
    b = fix.check_startup(s.device, s.profile, s.history)
    if b is None:
        print("The phone matches its last healthy check - nothing to fix.")
        return 0
    for line in b.lines():
        print(ascii_safe(line))
    if not b.explained or b.repair is None:
        return 2   # nothing droidforge did explains it: no automatic writes
    rep = executor.run(b.repair, s.device, cli_confirm(yes), dry_run=s.dry_run, history=s.history,
                       profile=s.profile, expert_mode=s.expert)
    if rep.status != "done":
        print(f"Repair plan {rep.status}{': ' + rep.error if rep.error else ''}")
        return 2
    regs = fix.recheck(s.device, s.profile)
    if regs:
        print("Still not right after the repair:")
        for r in regs:
            print(ascii_safe(f"  ! {r}"))
        print(ascii_safe(f"Manual path: {RESET_ALL_SETTINGS}"))
        return 2
    print("Healthy again.")
    return 0


def build_plan(args: argparse.Namespace, s: Session) -> Optional[Plan]:
    from droidforge.data import uad
    from droidforge.features import (
        ads, apps, debloat, defaults, dns, firewall, keepalive, keyboard, language, powerperms, privacy, region)
    dev, ex, data = s.device, s.expert, uad.load_cached()
    c = args.command
    if c == "debloat":
        if args.action == "enable":
            return debloat.enable_plan(dev, args.packages, s.profile, data, ex)
        fn = {"disable": debloat.disable_plan, "force": debloat.force_plan, "neuter": debloat.neuter_plan,
              "remove": debloat.remove_plan, "restore": debloat.restore_plan}[args.action]
        return fn(dev, args.packages, data, ex)
    if c == "telemetry":
        return privacy.telemetry_plan(dev, data, args.opt_in, args.force, ex)
    if c == "ads":
        return ads.ads_plan(dev, args.categories, data, ex)
    if c == "hijack":
        return privacy.install_hijack_plan(dev, data, args.lower_verification, not args.no_store_notifications, ex)
    if c == "dns":
        return dns.dns_plan(dev, args.provider, args.nextdns_id, args.host)
    if c == "firewall":
        if args.action == "reapply":
            return firewall.reapply_plan(dev, s.profile, data, ex)
        if args.action == "block":
            return firewall.block_plan(dev, args.packages, data, ex, s.profile)
        return firewall.unblock_plan(dev, args.packages, data, ex)
    if c == "install":
        if args.play:
            return apps.play_plan(dev, args.play)
        if args.folder:
            return apps.folder_plan(dev, Path(args.folder))
        if args.official:
            return apps.install_plan(dev, [apps.download(args.official, config.paths().sub("cache"))])
        return apps.install_plan(dev, [Path(a) for a in args.apks])
    if c == "swap":
        return defaults.swap_plan(dev, args.function, args.disable_coloros, data, ex, args.user)
    if c == "keepalive" and args.child_processes:
        return keepalive.child_process_plan(dev)
    if c == "keepalive" and args.phone_wide:
        return keepalive.phone_wide_plan(dev)
    if c == "keepalive" and args.phone_wide_undo:
        return keepalive.phone_wide_undo_plan(dev, s.profile.keepalive_prev)
    if c == "keepalive":
        pkgs = args.packages or pick_keepalive(dev, args.remove)
        if not pkgs:
            return None
        return keepalive.remove_plan(dev, pkgs) if args.remove else keepalive.keepalive_plan(dev, pkgs, data, ex)
    if c == "powerperms":
        if args.preset:
            return powerperms.preset_plan(dev, args.preset)
        return powerperms.grant_plan(dev, {args.app: args.perm} if args.app else {}, data, ex)
    if c == "language":
        if args.action == "open":
            return language.open_language_settings(dev)
        if args.action == "reset":
            return language.reset_app_language_plan(dev, args.packages, s.profile.app_locale_prev)
        return language.app_language_plan(dev, args.packages, args.locales)
    if c == "keyboard":
        return {"gboard": keyboard.gboard_plan, "chinese-off": keyboard.chinese_imes_plan,
                "secure": keyboard.secure_keyboard_plan, "languages": keyboard.gboard_languages_plan}[args.action](dev)
    if c == "region":
        return region.regional_plan(dev) if args.action == "regional" else region.datetime_plan(dev)
    if c == "reapply":
        from droidforge.features import ota
        rep = ota.check(dev, s.profile, data, ex)
        return rep.plan if rep.plan is not None else s.profile.reapply(dev, title="Re-apply saved changes")
    if c == "apply":
        import json

        from droidforge.engine.profile import import_plan
        return import_plan(json.loads(Path(args.profile).read_text(encoding="utf-8")), dev)
    if c == "import-legacy":
        from droidforge.engine.profile import legacy_import_plan
        return legacy_import_plan(Path(args.path), dev)
    if c == "undo":
        return s.history.undo(args.ids)
    if c == "rollback":
        return s.history.rollback_to(args.id)
    return None


PICKER_NEW_NAMES = 40   # app names read for the CLI picker per run (cached afterwards)


def pick_keepalive(dev: "Device", remove: bool, ask: Optional[Callable[[str], str]] = None) -> List[str]:
    """Numbered list of your apps with their keep-alive status; pick by number (1,4,7 / 2-9 / names)."""
    from droidforge.features import keepalive
    items = keepalive.candidates(dev)
    st = keepalive.statuses(dev, items)
    if remove:
        items = [p for p in items if st.get(p)]
    if not items:
        print("No apps to pick." if not remove else "No app is kept alive by droidforge.")
        return []
    from droidforge.adb import labels
    names = labels.lookup(dev, items, max_new=PICKER_NEW_NAMES)
    w = len(str(len(items)))
    for n, p in enumerate(items, 1):
        print(ascii_safe(f" {n:>{w}}) {names.get(p, ''):<24.24} {p:<44} {('[' + st[p] + ']') if st.get(p) else ''}"))
    try:
        text = (ask or input)("Pick apps (e.g. 1,4,7 or 2-9; Enter = cancel): ")
    except EOFError:
        return []
    return keepalive.parse_selection(text, items)


def run_cli_plan(s: Session, plan: Plan, yes: bool, allow_locked: Sequence[str] = ()) -> int:
    """0 done, 1 cancelled / nothing to do, 2 refused or stopped (the phone changed unexpectedly)."""
    from droidforge.engine import executor
    from droidforge.features import fix
    if not plan.steps:
        for line in [plan.title] + [f" ! {n}" for n in plan.notes]:
            print(ascii_safe(line))
        return 1
    rep = executor.run(plan, s.device, cli_confirm(yes, allow_locked=allow_locked), dry_run=s.dry_run,
                       history=s.history, profile=s.profile, expert_mode=s.expert)
    for r in rep.results:
        mark = "ok  " if r.ok else "FAIL"
        print(ascii_safe(f"[{mark}] {r.step.label}" + ("" if r.ok else f" -> {r.err or r.out}")))
    if rep.status == "stopped":
        for line in fix.from_report(rep).lines():
            print(ascii_safe(line))
        print("Run 'droidforge fix' to see the repair plan again.")
        return 2
    if rep.status == "refused":
        print(ascii_safe(f"Refused: {rep.error}"))
        return 2
    if rep.status == "cancelled":
        print("Cancelled - nothing was sent.")
        return 1
    refused = [r.requested.pkg for r in rep.results if not r.ok and r.requested.cmd.startswith("pm disable-user")
               and not r.requested.fallbacks]
    if refused:
        print(ascii_safe("The ROM refused to disable: " + ", ".join(p for p in refused if p)
                         + ". Try: droidforge debloat force <package> (suspend -> remove -> firewall + neuter)."))
    ids = [r.history_id for r in rep.results if r.history_id and r.ok and not r.dry_run]
    if ids:
        print(f"Undo just this plan: droidforge undo {' '.join(ids)}")
    if rep.recovery:
        print(ascii_safe(f"Recovery script (runs the undo from any shell with adb): {rep.recovery}"))
    if rep.offer_reboot:
        print("This was a risky plan: reboot the phone and run 'droidforge doctor' to re-check (R-11.9).")
    return 0


def cmd_audit(s: Session, what: str, as_json: bool, include_all: bool) -> int:
    import json

    from droidforge.features.audit import net, perms, signers
    dev = s.device
    if what == "perms":
        apps = [a for a in perms.scan(dev) if include_all or not a.system]
        if as_json:
            print(json.dumps([a.to_dict() for a in apps], indent=1))
        else:
            for p, item, kind in perms.rows(apps, include_all):
                print(ascii_safe(f"{p:<45} {kind:<10} {item}"))
    elif what == "signers":
        groups = signers.group(perms.scan(dev, with_ops=False))
        if as_json:
            print(json.dumps([{"digest": g.digest, "label": g.label, "packages": g.packages} for g in groups],
                             indent=1))
        else:
            for g in groups:
                print(ascii_safe(f"{g.label:<30} {g.digest[:16]:<16} {len(g.packages):>3}  "
                                 + ", ".join(g.packages[:8])))
    else:
        rep = net.scan(dev, include_all, include_all)
        if as_json:
            print(json.dumps({"blocked": rep.blocked, "note": rep.note, "connections": [c.to_dict()
                                                                                         for c in rep.conns]},
                             indent=1))
        else:
            if rep.note:
                print(ascii_safe(rep.note))
            for c in rep.conns:
                print(ascii_safe(f"{c.proto:<5} {c.local:<24} {c.remote:<24} {c.state:<12} "
                                 f"{','.join(c.apps) or c.uid}"))
        return 2 if rep.blocked else 0
    return 0


def cmd_keepalive_why(s: Session, pkgs: Sequence[str]) -> int:
    from droidforge.features import keepalive
    pkgs = list(pkgs) or list(s.profile.keepalive)
    if not pkgs:
        print("No app is kept alive by droidforge - name the apps: droidforge keepalive --why <package>...")
        return 1
    for line in keepalive.why_lines(s.device, pkgs):
        print(ascii_safe(line))
    return 0


def cmd_history(s: Session) -> int:
    for e in s.history.entries():
        state = "dry-run" if e.dry_run else "undone" if e.undone else "ok" if e.ok else "failed"
        print(ascii_safe(f"{e.id}  {e.ts[:19]}  {state:<7}  {e.label}"))
    return 0


def cmd_pair(args: argparse.Namespace, host: "Device", sleep: Callable[[float], None] = time.sleep) -> int:
    from droidforge.adb import hostcmd
    from droidforge.engine import executor
    from droidforge.features import wireless
    if args.code:
        plan = wireless.pair_plan(args.code[0], args.code[1], args.connect)
    else:
        p = wireless.new_pairing()
        print(wireless.render_ascii(wireless.qr_matrix(p.payload)))
        print(ascii_safe(wireless.PAIRING_HINT))
        addr = connect = None
        for _ in range(max(1, int(args.wait / 2))):
            rows = wireless.parse_services(hostcmd.mdns_services(host))
            addr = wireless.find_pairing(rows, p.name)
            if addr:
                connect = wireless.find_connect(rows, addr.split(":")[0])
                break
            sleep(2)
        if not addr:
            print("The phone did not show up. " + wireless.CODE_HINT.replace("here", "with --code"))
            return 1
        plan = wireless.pair_plan(addr, p.password, connect)
    rep = executor.run(plan, host, cli_confirm(args.yes))
    ok = rep.status == "done" and all(r.ok for r in rep.results)
    for r in rep.results:
        print(ascii_safe(f"[{'ok  ' if r.ok else 'FAIL'}] {r.step.label}" + ("" if r.ok else f" -> {r.err or r.out}")))
    if ok and plan.steps[-1].cmd.startswith("adb connect"):
        addr = plan.steps[-1].cmd.split()[-1]
        wireless.remember(addr)
        print(f"Connected. Use: droidforge --serial {addr}")
    return 0 if ok else 2


def cmd_update(args: argparse.Namespace, host: "Device", opener: Optional[Callable[..., object]] = None) -> int:
    from droidforge.engine import executor
    from droidforge.features import update
    try:
        tag = update.latest(opener) if opener else update.latest()
    except (OSError, ValueError) as e:
        print(ascii_safe(f"Could not check for updates: {e}"))
        return 1
    if not update.is_newer(tag):
        print(f"droidforge {__version__} is up to date (latest: {tag}).")
        return 0
    method = update.install_method()
    print(f"droidforge {tag} is available (installed: {__version__}, via {method}).")
    plan = update.upgrade_plan(method, tag)
    if args.check or not plan.steps:
        for n in plan.notes:
            print(ascii_safe(n))
        if args.check and plan.steps:
            print(f"Run 'droidforge update' to upgrade ({plan.steps[0].cmd}).")
        return 0
    rep = executor.run(plan, host, cli_confirm(args.yes), dry_run=args.dry_run)
    ok = rep.status == "done" and all(r.ok for r in rep.results)
    for r in rep.results:
        print(ascii_safe(f"[{'ok  ' if r.ok else 'FAIL'}] {r.step.label}" + ("" if r.ok else f" -> {r.err or r.out}")))
    return 0 if ok else (1 if rep.status == "cancelled" else 2)


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    _setup_logging(args.verbosity)
    if args.command is None:
        return run_tui(args)
    sink = console_sink()
    LOG.add_sink(sink)
    try:
        if args.expert:
            print(("\033[41;97m" + EXPERT_BANNER + "\033[0m") if sys.stderr.isatty() else EXPERT_BANNER,
                  file=sys.stderr)
        if args.command == "pair":
            return cmd_pair(args, HOST_FACTORY(args.simulate))
        if args.command == "update":
            return cmd_update(args, HOST_FACTORY(args.simulate))
        try:
            s = SESSION_FACTORY(simulate=args.simulate, serial=args.serial, expert=args.expert,
                                dry_run=args.dry_run)
        except ConnectError as e:
            LOG.error(str(e))
            return 1
        if args.command == "doctor":
            return cmd_doctor(s)
        if args.command == "fix":
            return cmd_fix(s, args.yes)
        if args.command == "history":
            return cmd_history(s)
        if args.command == "export":
            import json
            Path(args.profile).write_text(json.dumps(s.profile.export(), indent=2, sort_keys=True), encoding="utf-8")
            print(f"Profile exported to {args.profile}")
            return 0
        if args.command == "report":
            from droidforge.engine import report
            print(f"Report written: {report.write(s.device, s.history, args.since, args.audit)}")
            return 0
        if args.command == "audit":
            return cmd_audit(s, args.what, args.json, args.all)
        if args.command == "keepalive" and args.why:
            return cmd_keepalive_why(s, args.packages)
        if args.command == "uad-update":
            from droidforge.data import uad
            ok, msg = uad.update()
            print(msg)
            return 0 if ok else 1
        try:
            plan = build_plan(args, s)
        except (ValueError, KeyError, OSError) as e:
            LOG.error(str(e))
            return 2
        if plan is None:
            return 1
        locked = [x.strip() for x in args.allow_locked.split(",") if x.strip()]
        code = run_cli_plan(s, plan, args.yes, locked)
        if args.command == "reapply" and code == 0:
            from droidforge.features import ota
            ota.acknowledge(s.profile, s.device)
        return code
        return 1
    finally:
        LOG.remove_sink(sink)
