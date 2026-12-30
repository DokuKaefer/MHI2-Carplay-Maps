#!/usr/bin/env python3
"""Exercise wireless rollback and retry in a disposable Linux container."""
import argparse
import ast
import hashlib
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

here = Path(__file__).resolve().parent
wireless = here.parent / "repo/MU1367/wireless-native"
owl = wireless / "openwl-s2"
old = here / "original"
folder = "carplay-mu1367-openwl-s2"
parser = argparse.ArgumentParser()
parser.add_argument("version", choices=("before", "after"))
parser.add_argument("suite", choices=("regression", "matrix", "existing", "expanded"))
parser.add_argument("shell", choices=("bash", "ksh"))
args = parser.parse_args()
shell = "/bin/" + args.shell
source = old if args.version == "before" else owl
sha = lambda b: hashlib.sha256(b).hexdigest()


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    return path


def render(p, src):
    # The release builder inserts a firmware-specific target table here.
    # One new text file + one existing text file exercise MISSING and a real backup.
    table = r'''JXE_SHA=FIXTURE_JXE
KEYS='k00 k01'
REVERSE_KEYS='k01 k00'
target(){ case "$1" in
 k00) echo "$M/mnt/app/wlcp/bt/demo";;
 k01) echo "$M/mnt/app/carplaymaps/altscreen-most-bridge";;
 *) return 1;;esac; }
mode(){ echo 755; }
before_ok(){ case "$1" in
 k00) absent "$2";;
 k01) regular "$2";;
 *) return 1;;esac; }
stage_payload(){ cp "$P/payload/$1" "$2" && check "$2" "$(digest "$P/payload/$1")"; }
baseline_ok(){ check "$M/mnt/app/eso/bin/apps/btstack" FIXTURE_BT; }
uitune_ok(){ absent "$M/mnt/app/eso/hmi/lsd/jars/UITuning.jar"; }'''
    table = table.replace("FIXTURE_BT", sha(b"bt\n")).replace("FIXTURE_JXE", JXE)
    control = (src / "control.sh.in").read_text().replace("@TABLE@", table)
    control = control.replace("@PROFILES@", "MU1367/791").replace("@ROOT@", folder)
    actions = (src / "actions.sh").read_text().replace("@ROOT@", folder).replace("/bin/ksh", shell)
    build = "host-" + sha((control + actions).encode())[:12]
    write(p / "control.sh", control.replace("@BUILD@", build))
    write(p / "actions.sh", actions)
    write(p / "VERSION", build + "\n")
    write(p / "merge-openwl.sh", (owl / "merge-openwl.sh").read_bytes())
    write(p / "payload/k00", "new\n")
    write(p / "payload/k01", "updated\n")
    write(p / "verify", b"host replaces this")
    checked = ("control.sh", "actions.sh", "VERSION", "merge-openwl.sh", "payload/k00", "payload/k01", "verify")
    write(p / "payload-check.sh", "".join('check "$P/%s" %s || return 1\n' %
          (name, sha((p / name).read_bytes())) for name in checked))


def load_tests():
    # Keep the existing host fixtures, their verifier and the PR tests. Skip
    # module initialization that reads firmware captures and private ZIPs.
    host = owl / "test-host.py"
    tree = ast.parse(host.read_text().replace("/bin/ksh", shell))
    constants = {"JXE", "ON", "LSD", "CONN", "BRIDGE", "CORE", "UAPUTL", "CAR_JARS"}
    tree.body = [node for node in tree.body if isinstance(node, ast.ClassDef) or
                 (isinstance(node, ast.Assign) and any(isinstance(n, ast.Name) and n.id in constants
                                                       for n in ast.walk(node.targets[0])))]
    exec(compile(tree, str(host), "exec"), globals())
    global BASES, CORE155, SUP155
    CORE155, SUP155 = b"core", b"supervisor"
    data = {BRIDGE: b"original\n", LSD: b'BOOTCLASSPATH="$BOOTCLASSPATH -Xbootclasspath/p:/test.jar"\n$J9 $VMOPTIONS\n',
            BUN: b"Bundle.Startup.Lateload = 1\n", CONN: b"fixture\n"}
    BASES = {"car": data, "test5": dict(data, **{WRAP: b"old wrapper\n"})}
    write(FW / "stock-btstack", "bt\n")
    if args.suite == "expanded":
        from expanded import render_expanded
        globals()["P790"] = False
        render_expanded(globals(), BUILD / "sd-card/Custom/carplay_mu1367_openwl")
    else:
        render(BUILD / "sd-card/Custom/carplay_mu1367_openwl", source)


def matrix():
    done = 0

    class Menu(T):
        def setUp(self):
            super().setUp()
            self.actions(self.p)
            c = self.sd / "Custom"
            self.v = c / "carplay_mu1367_v173"
            write(self.v / "actions.sh", (wireless / "v173/actions.sh").read_text().replace("/bin/ksh", shell))
            for sub in ("carplay_mu1367_guidance_v3", "carplay_mu1367_v16_removal/Custom/carplay_mu1367_input_profile"):
                write(c / sub / "actions.sh", "echo UNEXPECTED_BASE_CALL; exit 97\n")
            write(c / "carplay_mu1367_guidance_v3/release-versions.sh", "RELEASE_CURRENT=yes\n")
            for tile, key in (("01-audio-tile", "P1A"), ("02-map-tile", "MAP")):
                write(c / "ui_tuning" / tile / "control.sh", f"echo UITUNE_{key}_STATE=installed\n")
            self.base("car")
            self.app = self.r / "mnt/app"
            self.saved = self.app / folder
            self.state = self.saved / "STATE"
            self.new = self.app / "wlcp/bt/demo"
            self.orig = self.r / BRIDGE
            self.pair = self.r / "mnt/persist/wlcp"
            self.gate = self.r / "ramdisk/.cpmap-v173-reboot"
            for name in ("carplay-mu1367-guidance-v3", "carplay-mu1367-map-only"):
                write(self.app / name / "STATE", "installed\n")
            self.before = self.snap()

        def actions(self, p):
            # T.setUp already swapped the input verifier and pinned its new hash.
            self.verifier = (p / "verify").read_bytes()
            self.assertTrue(self.r.resolve().is_relative_to(work))
            self.assertTrue(self.sd.resolve().is_relative_to(work))
            self.assertNotEqual(self.r, self.sd)

        def switch(self, src):
            # Only the SD changes. The unit, saved controller and backups stay put.
            render(self.p, src)
            pin = sha((self.p / "verify").read_bytes())
            write(self.p / "verify", self.verifier).chmod(0o755)
            checks = self.p / "payload-check.sh"
            checks.write_text(checks.read_text().replace(pin, sha(self.verifier)))

        def step(self, action, rc, msg, **env):
            result = subprocess.run([shell, self.v / "actions.sh", action, self.v], text=True, capture_output=True,
                                    timeout=15, cwd=self.r, env=dict(self.env, **env))
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, rc, output)
            self.assertIn(msg, output)
            self.assertNotIn("UNEXPECTED_BASE_CALL", output)
            if msg != "OPENWL_ROLLBACK_INCOMPLETE":
                self.assertNotIn("OPENWL_ROLLBACK_INCOMPLETE", output)
            state = self.state.read_text().strip() if self.state.is_file() else "absent"
            print(f"  {action} rc={rc} state={state} {msg}", flush=True)
            return output

        def complete(self):
            self.step("install", 0, "V173_RESTART_REQUIRED=WIRELESS_INSTALLED")
            self.assertTrue(self.gate.exists())
            self.assertEqual(self.new.read_bytes(), b"new\n")
            self.assertEqual(self.orig.read_bytes(), b"updated\n")
            self.assertEqual(self.state.read_text(), "installed\n")
            self.reboot()
            self.step("install", 0, "V173_COMPLETE")
            self.assertFalse(self.gate.exists())

        def persistent(self):
            return {f.relative_to(self.r): (f.readlink() if f.is_symlink() else
                    f.read_bytes() if f.is_file() else None, f.lstat().st_mode)
                    for f in self.r.rglob("*") if "ramdisk" not in f.parts}

    def check(name, trial):
        nonlocal done
        t = Menu()
        print(f"CASE {name}", flush=True)
        t.setUp()
        try:
            trial(t)
        finally:
            t.tearDown()
        print(f"PASS {name}")
        done += 1

    def happy(t):
        t.complete()
        t.step("remove-wireless", 0, "OPENWL_SNAPSHOT_RESTORED_FULL_REBOOT_REQUIRED")
        t.assertEqual(t.state.read_text(), "removed\n")
        t.original()
        t.reboot()
        t.complete()
    check("install-remove-reinstall", happy)

    def rollback(t, key="k00", keep=False):
        if keep:
            write(t.pair / "KEPT_FOR_UPGRADE", "")
            write(t.pair / "pairing/keys", "pairing\n")
            t.before = t.snap()
        out = t.step("install", 1, "OPENWL_SNAPSHOT_RESTORED", CPMAP_TEST_FAIL_AFTER_KEY=key)
        t.assertIn("INJECTED_COMMIT_FAILURE", out)
        t.assertNotIn("OPENWL_ROLLBACK_CHECK", out)
        t.assertEqual(t.state.read_text(), "removed\n")
        t.original()
        if args.version == "before":
            t.assertTrue(t.new.parent.is_dir())
            t.assertEqual(list(t.new.parent.iterdir()), [])
        else:
            t.assertFalse(os.path.lexists(t.app / "wlcp"))
            t.assertEqual([x.name for x in (t.saved / "rollback-dir-0").rglob("*")], ["bt"])
            t.assertEqual((t.saved / "backup/k01").read_bytes(), b"original\n")
        t.reboot()
        if not keep:
            for a in ("recover-wireless", "remove-wireless"):
                t.step(a, 0, "V173_WIRELESS_NOT_INSTALLED")
        if args.version == "before":
            t.step("install", 1, "UNKNOWN_EARLIER_FILES_" + str(t.app / "wlcp"))
            # Counterfactual on empty fixture directories only.
            t.new.parent.rmdir()
            (t.app / "wlcp").rmdir()
            print("  CONTROL manually removed empty fixture directories")
        t.complete()
        if keep:
            t.assertEqual((t.pair / "pairing/keys").read_text(), "pairing\n")

    check("rollback-failure-first-file", rollback)
    check("rollback-failure-last-file", lambda t: rollback(t, "k01"))
    check("rollback-retained-pairing", lambda t: rollback(t, "k01", True))
    if args.version != "before":
        from boundaries import exercise
        exercise(check, write, old, owl, shell)

    print(f"MATRIX_PASS {done} cases")
    return True


def run():
    print(args, flush=True)
    load_tests()
    if args.suite in ("regression", "expanded"):
        names = ["test_every_write_failure_and_power_cut_restores",
                 "test_rollback_preserves_unexpected_wireless_entries"]
        if args.suite == "expanded":
            names += ["test_install_and_uninstall_give_back_every_byte_on_both_bases",
                      "test_refusals_change_nothing"]
    elif args.suite == "existing":
        names = ["test_upgrade_keeps_the_pairing_for_the_next_install",
                 "test_installs_after_an_uninstalled_earlier_build_and_keeps_its_snapshot",
                 "test_reinstalls_this_build_after_its_removal_and_a_changed_base",
                 "test_car_gps_and_address_switches", "test_logs_never_hold_secrets_and_removal_waits_for_the_phone"]
        if not (BUILD / "sd-card/Custom/carplay_mu1367_openwl/payload/wlcp-guard.sh").exists():
            T.test_car_gps_and_address_switches = unittest.skip("needs real wlcp-guard.sh and wlcpd")(T.test_car_gps_and_address_switches)
    else:
        return matrix()
    assert names
    suite = unittest.TestSuite(T(name) for name in names)
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    if not Path("/.dockerenv").exists() or os.getuid() != 1000 or os.access(here, os.W_OK) or sys.flags.optimize:
        sys.exit("Run in the unprivileged, read-only Docker fixture.")
    with tempfile.TemporaryDirectory(prefix="cpmap-") as directory:
        work = Path(directory).resolve()
        os.environ.clear()
        os.environ.update(PATH="/bin:/usr/bin", TMPDIR=str(work), HOME=str(work),
                          CPMAP_TEST_ROOT=str(work / "unit"), CPMAP_TEST_SD=str(work / "sd"))
        tempfile.tempdir = str(work)
        BUILD, FW = work / "inputs", work / "fixture"
        sys.exit(0 if run() else 1)
