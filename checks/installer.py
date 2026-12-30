#!/usr/bin/env python3
"""Offline review harness. Run in the disposable Linux container, see the review report."""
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
parser.add_argument("suite", choices=("regression", "matrix", "existing"))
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
    constants = {"JXE", "ON", "LSD", "CONN", "BRIDGE", "CORE", "UAPUTL"}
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
    render(BUILD / "sd-card/Custom/carplay_mu1367_openwl", source)


def matrix():
    after = args.version == "after"
    retained = "EXPERIMENTAL_PREPARED_SNAPSHOT_RETAINED_REBOOT_REQUIRED"
    receipt = "INSTALLED_RECEIPT_CORRUPT"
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
            self.assertNotIn("OPENWL_ROLLBACK_INCOMPLETE", output)
            if rc:
                self.assertNotIn(retained, output)
            state = self.state.read_text().strip() if self.state.is_file() else "absent"
            print(f"  {action} rc={rc} state={state} {msg}", flush=True)
            return output

        def stop(self, keep=False):
            if keep:
                write(self.pair / "KEPT_FOR_UPGRADE", "")
                write(self.pair / "pairing/keys", "pairing\n")
                self.before = self.snap()
            self.tool("mv", '''state=$CPMAP_TEST_ROOT/mnt/app/carplay-mu1367-openwl-s2/STATE
if [ "$2" = "$state" ] && [ "$1" = "$state.new" ] && [ "$(cat "$1")" = prepared ] &&
   [ ! -e "$CPMAP_TEST_SD/failed-once" ];then
    echo "$1 -> $2" >> "$CPMAP_TEST_SD/failed-once"
    exit 1
fi
exec /bin/mv "$@"''')
            self.step("install", 1, "OPENWL_FAIL=PREPARE_TRANSACTION")
            self.assertEqual(len((self.sd / "failed-once").read_text().splitlines()), 1)
            self.assertEqual(self.state.read_text(), "collecting\n")
            self.assertEqual((self.saved / "STATE.new").read_text(), "prepared\n")
            self.assertEqual((self.saved / "BACKUPS_READY").read_bytes(), b"")
            self.assertEqual((self.saved / "backup/k01").read_bytes(), b"original\n")
            index = (self.saved / "backup.index").read_bytes()
            self.assertEqual(index, ("k00 MISSING\nk01 " + sha(b"original\n") + "\n").encode())
            self.assertEqual(sha(index), (self.saved / "backup.index.sha256").read_text().strip())
            self.assertEqual((self.saved / "control.sh").read_bytes(), (self.p / "control.sh").read_bytes())
            for name in ("backup/k00", "installed.index", "installed.index.sha256", "stage"):
                self.assertFalse((self.saved / name).exists())
            self.original()
            self.assertFalse(self.gate.exists())
            self.reboot()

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

    def rollback(t):
        t.assertIn("INJECTED_COMMIT_FAILURE", t.step("install", 1, "OPENWL_SNAPSHOT_RESTORED",
                                                    CPMAP_TEST_FAIL_AFTER_KEY="k00"))
        t.assertEqual(t.state.read_text(), "removed\n")
        t.original()
        t.assertTrue(t.new.parent.is_dir())
        t.assertEqual(list(t.new.parent.iterdir()), [])
        t.reboot()
        for a in ("recover-wireless", "remove-wireless"):
            t.step(a, 0, "V173_WIRELESS_NOT_INSTALLED")
        t.step("install", 1, "UNKNOWN_EARLIER_FILES_" + str(t.app / "wlcp"))
        # Counterfactual on empty fixture directories only.
        t.new.parent.rmdir()
        (t.app / "wlcp").rmdir()
        t.complete()
    check("2a-empty-folders-and-control", rollback)

    def sealed(t, a, keep=False, leftover=True):
        t.stop(keep)
        if not leftover:
            (t.saved / "STATE.new").unlink()
        prev = t.persistent()
        if not after:
            t.step(a, 1, receipt)
            t.assertEqual(t.persistent(), prev)
            return
        out = t.step(a, 0, retained)
        t.assertIn("V173_RESTART_REQUIRED=WIRELESS_REMOVED", out)
        t.assertTrue(t.gate.exists())
        t.assertEqual(t.state.read_text(), "removed\n")
        prev.pop((t.saved / "STATE.new").relative_to(t.r), None)
        prev[t.state.relative_to(t.r)] = (b"removed\n", t.state.stat().st_mode)
        t.assertEqual(t.persistent(), prev)
        t.step("install", 1, "RESTART_THE_UNIT_FIRST")
        t.reboot()
        t.complete()
        t.assertEqual(len((t.sd / "failed-once").read_text().splitlines()), 1)
        if keep:
            t.assertEqual((t.pair / "pairing/keys").read_text(), "pairing\n")
    for action in ("install", "recover-wireless", "remove-wireless", "restore-oem", "uninstall"):
        check("2b-" + action, lambda t: sealed(t, action))
    check("2b-kept-pairing", lambda t: sealed(t, "recover-wireless", True))
    check("2b-no-state-new", lambda t: sealed(t, "install", False, False))

    def refusal(t, edit, msg):
        t.stop()
        edit(t)
        before = t.persistent()
        t.step("recover-wireless", 1, msg)
        if edit is kept_enabled and not after:
            # The released all_off removes this flag even when the controller refuses.
            t.assertFalse((t.pair / "ENABLED").exists())
            before.pop((t.pair / "ENABLED").relative_to(t.r))
            print("  Original wrapper removed ENABLED on refusal")
        t.assertEqual(t.persistent(), before)
        t.assertFalse(t.gate.exists())

    def kept_enabled(t):
        write(t.pair / "KEPT_FOR_UPGRADE", "")
        write(t.pair / "ENABLED", "unexpected")

    def state_link(t):
        t.state.unlink()
        t.state.symlink_to(write(t.r / "unrelated", "collecting\n"))

    corrupt = "SNAPSHOT_CORRUPT_NO_FILES_CHANGED"
    for label, change, error in [
        ("missing-backup", lambda t: (t.saved / "backup/k01").unlink(), corrupt),
        ("damaged-backup", lambda t: write(t.saved / "backup/k01", "bad"), corrupt),
        ("unexpected-backup", lambda t: write(t.saved / "backup/k00", "foreign"), corrupt),
        ("wrong-hash", lambda t: write(t.saved / "backup.index.sha256", "0"*64), corrupt),
        ("missing-key-valid-hash", lambda t: (write(t.saved / "backup.index", "k00 MISSING\n"),
            write(t.saved / "backup.index.sha256", sha(b"k00 MISSING\n"))), corrupt),
        ("changed-original", lambda t: write(t.orig, "foreign"), receipt),
        ("unexpected-new", lambda t: write(t.new, "foreign"), receipt),
        ("unsafe-target", lambda t: (t.orig.unlink(), t.orig.symlink_to(t.r / "missing")), "TARGET_SYMLINK_OR_TYPE"),
        ("wrong-version", lambda t: write(t.saved / "VERSION", "other\n"), "WRONG_OR_MISSING_RECOVERY_BUILD"),
        ("stage-dir", lambda t: (t.saved / "stage").mkdir(), receipt),
        ("partial-index", lambda t: write(t.saved / "installed.index", "bad"), receipt),
        ("orphan-hash", lambda t: write(t.saved / "installed.index.sha256", "bad"), receipt),
        ("wrong-state-new", lambda t: write(t.saved / "STATE.new", "installing\n"), receipt),
        ("symlink-state", state_link, receipt),
        ("kept-enabled", kept_enabled, receipt),
        ("dangling-index", lambda t: (t.saved / "installed.index").symlink_to(t.r / "missing"), receipt),
        ("staged-target", lambda t: write(Path(str(t.orig) + ".wcpn-new"), "foreign"), receipt),
        ("foreign-app", lambda t: write(t.app / "wlcp/other", "x"), receipt),
        ("foreign-ota", lambda t: write(t.r / "mnt/ota/wlcp/other", "x"), receipt),
        ("foreign-persist", lambda t: write(t.pair / "other", "x"), receipt),
        ("installing-no-receipt", lambda t: write(t.state, "installing\n"), receipt),
        ("installed-no-receipt", lambda t: write(t.state, "installed\n"), receipt),
        ("wrong-profile", lambda t: write(t.r / PROF, "MU1367/790\n"), "MU1367_PROFILE_REQUIRED"),
    ]:
        check(label, lambda t: refusal(t, change, error))

    def incomplete(t):
        t.stop()
        (t.saved / "BACKUPS_READY").unlink()
        (t.saved / "backup/k01").unlink()
        t.step("recover-wireless", 0, "INCOMPLETE_SNAPSHOT_RETAINED")
        t.assertFalse(t.saved.exists())
        t.assertEqual(len(list(t.app.glob(folder + ".incomplete-*"))), 1)
        t.original()
        t.reboot()
        t.complete()
    check("unsealed-archive", incomplete)

    def prepared(t):
        t.stop()
        write(t.state, "prepared\n")
        write(t.saved / "stage/k00", "partial")
        t.step("recover-wireless", 0, retained)
        t.original()
        t.reboot()
        t.complete()
    check("existing-prepared-path", prepared)

    if after:
        def retry(t):
            t.stop()
            t.tool("mv", '''state=$CPMAP_TEST_ROOT/mnt/app/carplay-mu1367-openwl-s2/STATE
if [ "$2" = "$state" ] && [ "$1" = "$state.new" ] && [ "$(cat "$1")" = removed ] &&
   [ ! -e "$CPMAP_TEST_SD/remove-failed" ];then
    : > "$CPMAP_TEST_SD/remove-failed"
    exit 1
fi
exec /bin/mv "$@"''')
            t.step("recover-wireless", 1, "PREPARED_RECOVERY_FAILED")
            t.assertEqual(t.state.read_text(), "collecting\n")
            t.assertEqual((t.saved / "STATE.new").read_text(), "removed\n")
            t.reboot()
            t.step("recover-wireless", 0, retained)
            t.original()
            t.reboot()
            t.complete()
        check("retry-failed-recovery-rename", retry)

    def advanced(t, variant):
        t.step("install", 1, "SIMULATED_POWER_INTERRUPTION", CPMAP_TEST_INTERRUPT_AFTER_KEY="k00")
        t.assertEqual(t.state.read_text(), "installing\n")
        t.assertEqual(t.new.read_bytes(), b"new\n")
        t.assertEqual(t.orig.read_bytes(), b"original\n")
        t.reboot()
        if variant == "edited":
            write(t.new, "third-party")
            before = t.persistent()
            t.step("recover-wireless", 1, "UNKNOWN_CHANGED_TARGET_PRESERVED")
            t.assertEqual(before, t.persistent())
            return
        if variant == "stale-state":
            write(t.state, "collecting\n")
        out = t.step("recover-wireless", 0, "OPENWL_SNAPSHOT_RESTORED")
        t.assertNotIn(retained, out)
        t.original()
        t.reboot()
        t.complete()
    for variant in ("partial", "edited", "stale-state"):
        check("advanced-" + variant, lambda t: advanced(t, variant))

    if after:
        def saved_old(t):
            t.switch(old)
            t.stop()
            original = t.persistent()
            t.switch(owl)
            t.assertNotEqual((t.p / "VERSION").read_text(), (t.saved / "VERSION").read_text())
            t.assertNotEqual((t.p / "control.sh").read_bytes(), (t.saved / "control.sh").read_bytes())
            for a in ("recover-wireless", "install"):
                t.step(a, 1, receipt)
                t.assertEqual(original, t.persistent())
        check("old-saved-new-SD", saved_old)

        def saved_new(t, keep):
            t.stop(keep)
            original = t.persistent()
            t.switch(old)
            if keep:
                t.step("recover-wireless", 1, receipt)
                t.assertEqual(original, t.persistent())
            else:
                t.step("recover-wireless", 0, retained)
                t.original()
        check("new-saved-old-SD", lambda t: saved_new(t, False))
        check("new-saved-old-SD-with-pairing", lambda t: saved_new(t, True))

    print(f"MATRIX_PASS {done} cases")
    return True



def run():
    print(args, flush=True)
    load_tests()
    if args.suite == "regression":
        names = [name for name in dir(T) if name.startswith("test_recover_when_")]
    elif args.suite == "existing":
        names = ["test_every_write_failure_and_power_cut_restores", "test_upgrade_keeps_the_pairing_for_the_next_install",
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
    with tempfile.TemporaryDirectory(prefix="cpmap-") as directory:
        work = Path(directory).resolve()
        os.environ.clear()
        os.environ.update(PATH="/bin:/usr/bin", TMPDIR=str(work), HOME=str(work),
                          CPMAP_TEST_ROOT=str(work / "unit"), CPMAP_TEST_SD=str(work / "sd"))
        tempfile.tempdir = str(work)
        BUILD, FW = work / "inputs", work / "fixture"
        sys.exit(0 if run() else 1)
