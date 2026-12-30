"""Rollback and retry edge cases. Imported only in the isolated Linux fixture."""
import os
import subprocess


def exercise(check, write, old, owl, shell):
    warning = "OPENWL_ROLLBACK_CHECK_WLCP_BEFORE_RETRY"
    restored = "OPENWL_SNAPSHOT_RESTORED"
    gate = "UNKNOWN_EARLIER_FILES_"
    fault = dict(CPMAP_TEST_FAIL_AFTER_KEY="k00")

    def fail_closed(t):
        t.assertEqual(t.state.read_text(), "removed\n")
        t.assertEqual(t.orig.read_bytes(), b"original\n")
        t.assertFalse(os.path.lexists(t.new))
        t.assertFalse(list(t.saved.glob("rollback-dir-*")))
        t.reboot()
        before = t.persistent()
        t.step("install", 1, gate + str(t.app / "wlcp"))
        t.assertEqual(t.persistent(), before)

    def unknown(t, path, kind):
        target = t.app / "wlcp" / path
        victim = write(t.r / "unrelated" / "value", "safe")
        body = {"file": 'printf foreign > "$ITEM"', "directory": 'mkdir "$ITEM"',
                "dangling": 'ln -s "$CPMAP_TEST_ROOT/missing" "$ITEM"',
                "link": 'ln -s "$CPMAP_TEST_ROOT/unrelated" "$ITEM"'}[kind]
        t.tool("mv", '''if [ "$2" = "$CPMAP_TEST_ROOT/mnt/app/wlcp/bt/demo" ];then
 ''' + body + '''
fi
exec /bin/mv "$@"''')
        out = t.step("install", 1, restored, ITEM=str(target), **fault)
        t.assertIn(warning, out)
        fail_closed(t)
        t.assertEqual(victim.read_text(), "safe")
        if kind == "file":
            t.assertEqual(target.read_bytes(), b"foreign")
        elif kind == "directory":
            t.assertTrue(target.is_dir() and not target.is_symlink())
        else:
            t.assertEqual(target.readlink(), t.r / ("missing" if kind == "dangling" else "unrelated"))

    for prefix in ("", "bt/"):
        for name, kind in (("visible text", "file"), (".hidden", "file"), ("..extra", "file"),
                           ("*", "file"), ("empty", "directory"), (".broken", "dangling"), ("link", "link")):
            check("preserve-" + prefix + name, lambda t: unknown(t, prefix + name, kind))

    def preexisting(t, path, link=False):
        p = t.r / path
        if link:
            victim = write(t.r / "unrelated/keep", "safe")
            p.symlink_to(victim.parent)
        else:
            p.mkdir()
        original = t.persistent()
        t.step("install", 1, gate + str(p))
        t.assertEqual(original, t.persistent())
    for directory in ("mnt/app/wlcp", "mnt/ota/wlcp", "mnt/persist/wlcp"):
        check("refuse-" + directory, lambda t: preexisting(t, directory))
    check("refuse-wlcp-link", lambda t: preexisting(t, "mnt/app/wlcp", True))

    def direct(t, bt):
        # The top-level wrapper normally rejects this before control.sh runs.
        w = t.app / "wlcp"
        w.mkdir()
        if bt:
            t.new.parent.mkdir()
        prior = {p: p.stat().st_ino for p in (w, t.new.parent) if p.is_dir()}
        result = subprocess.run([shell, t.p / "control.sh", "install", t.p], text=True, capture_output=True,
                                timeout=15, cwd=t.r, env=dict(t.env, **fault))
        t.assertEqual(result.returncode, 1, result)
        t.assertIn(restored, result.stdout)
        t.assertIn("INJECTED_COMMIT_FAILURE", result.stdout)
        t.assertEqual({p: p.stat().st_ino for p in prior}, prior)
        t.assertEqual(t.new.parent.exists(), bt)
        t.assertEqual(len(list(t.saved.glob("rollback-dir-*"))), 0 if bt else 1)
        t.original()
        t.reboot()
        t.step("install", 1, gate + str(w))
    check("direct-controller-existing-parent", lambda t: direct(t, False))
    check("direct-controller-both-existing", lambda t: direct(t, True))

    def partial(t, which, collision):
        t.tool("mkdir", '''if [ "$1" = "$WHERE" ];then
 [ "$OTHER_CREATOR" != yes ] || /bin/mkdir "$1"
 exit 1
fi
exec /bin/mkdir "$@"''')
        out = t.step("install", 1, "OPENWL_FAIL=TARGET_DIRECTORY", WHERE=str(t.app / which),
                     OTHER_CREATOR="yes" if collision else "no")
        t.assertIn(restored, out)
        t.assertEqual(t.state.read_text(), "removed\n")
        (t.t / "mkdir").unlink()
        if collision:
            t.assertTrue((t.app / which).is_dir())
            fail_closed(t)
        else:
            t.assertNotIn(warning, out)
            t.assertFalse(os.path.lexists(t.app / "wlcp"))
            if which.endswith("/bt"):
                t.assertEqual(list((t.saved / "rollback-dir-0").iterdir()), [])
            t.original()
            t.reboot()
            t.complete()
    for where in ("wlcp", "wlcp/bt"):
        check("mkdir-failure-" + where, lambda t: partial(t, where, False))
        check("mkdir-collision-" + where, lambda t: partial(t, where, True))

    def deny_move(t):
        t.tool("mv", '''if [ "$1" = "$CPMAP_TEST_ROOT/mnt/app/wlcp" ];then exit 1;fi
exec /bin/mv "$@"''')
        t.assertIn(warning, t.step("install", 1, restored, **fault))
        t.assertTrue(t.new.parent.is_dir())
        fail_closed(t)
    check("failed-archive-move", deny_move)

    def stage_error(t, phase):
        if phase == "copy":
            t.tool("cp", '''case "$2" in */wlcp/bt/demo.wcpn-new)
 echo partial > "$2"
 exit 1;;
esac
exec /bin/cp "$@"''')
        else:
            t.tool("mv", '''case "$2" in */wlcp/bt/demo) exit 1;;esac
exec /bin/mv "$@"''')
        reason = "STAGE_WRITE" if phase == "copy" else "COMMIT_FILE"
        out = t.step("install", 1, "OPENWL_FAIL=" + reason)
        t.assertIn(restored, out)
        t.assertNotIn(warning, out)
        t.assertFalse(os.path.lexists(t.app / "wlcp"))
        t.assertEqual(list((t.saved / "rollback-dir-0/bt").iterdir()), [])
        t.original()
        (t.t / ("cp" if phase == "copy" else "mv")).unlink()
        t.reboot()
        t.complete()
    for phase in ("copy", "commit"):
        check("failed-staging-" + phase, lambda t: stage_error(t, phase))

    def unreadable(t, level):
        item = t.app / level
        t.tool("mv", '''case "$2" in */wlcp/bt/demo)
 echo hidden > "$FOLDER/.keep"
 chmod 311 "$FOLDER";;
esac
exec /bin/mv "$@"''')
        try:
            out = t.step("install", 1, restored, FOLDER=str(item), **fault)
            t.assertIn(warning, out)
            t.assertEqual((item / ".keep").read_text(), "hidden\n")
        finally:
            if item.is_dir():
                item.chmod(0o755)
        fail_closed(t)
    for level in ("wlcp", "wlcp/bt"):
        check("unreadable-" + level, lambda t: unreadable(t, level))

    def noglob(t):
        result = subprocess.run([shell, "-f", t.p / "control.sh", "install", t.p], text=True, capture_output=True,
                                timeout=15, cwd=t.r, env=dict(t.env, **fault))
        t.assertEqual(result.returncode, 1, result)
        t.assertIn(restored, result.stdout)
        t.assertIn(warning, result.stdout)
        fail_closed(t)
    check("disabled-globbing", noglob)

    def restore_error(t, phase):
        if phase == "backup":
            t.tool("cp", '''case "$2" in */backup/k01) exit 1;;esac
exec /bin/cp "$@"''')
        else:
            t.tool("mv", '''case "$2" in */STATE) if [ "$(cat "$1")" = removed ];then exit 1;fi;;esac
exec /bin/mv "$@"''')
        out = t.step("install", 1, "OPENWL_ROLLBACK_INCOMPLETE", CPMAP_TEST_FAIL_AFTER_KEY="k01")
        t.assertNotIn(restored, out)
        t.assertEqual(t.state.read_text(), "installing\n")
        if phase == "backup":
            t.assertFalse(list(t.saved.glob("rollback-dir-*")))
            t.assertTrue(t.new.parent.is_dir())
        else:
            # File restoration and directory checks completed before recording removed.
            t.assertEqual(list((t.saved / "rollback-dir-0/bt").iterdir()), [])
            t.assertFalse(os.path.lexists(t.app / "wlcp"))
        (t.t / ("cp" if phase == "backup" else "mv")).unlink()
        t.reboot()
        t.step("recover-wireless", 0, restored)
        t.original()
        t.reboot()
        t.complete()
    for phase in ("backup", "state"):
        check("failed-restore-" + phase, lambda t: restore_error(t, phase))

    def repeat(t):
        t.tool("mv", '''if [ "$2" = "$CPMAP_TEST_ROOT/mnt/app/wlcp/bt/demo" ] && [ ! -e "$CPMAP_TEST_SD/once" ];then
 r=$CPMAP_TEST_ROOT/mnt/app/carplay-mu1367-openwl-s2
 ln -s "$CPMAP_TEST_ROOT/missing" "$r/rollback-dir-0"
 mkdir "$r/rollback-dir-1"
 echo existing > "$r/rollback-dir-1/keep"
 echo untouched > "$r/rollback-dir-2"
 : > "$CPMAP_TEST_SD/once"
fi
exec /bin/mv "$@"''')
        for n in range(3, 6):
            t.step("install", 1, restored, **fault)
            t.assertFalse(os.path.lexists(t.app / "wlcp"))
            t.assertEqual(list((t.saved / f"rollback-dir-{n}/bt").iterdir()), [])
            t.original()
            t.reboot()
        t.complete()
        t.assertEqual((t.saved / "rollback-dir-0").readlink(), t.r / "missing")
        t.assertEqual((t.saved / "rollback-dir-1/keep").read_text(), "existing\n")
        t.assertEqual((t.saved / "rollback-dir-2").read_text(), "untouched\n")
        t.assertEqual(len(list(t.saved.glob("rollback-dir-*/bt"))), 3)
    check("repeated-rollback-and-archive-collisions", repeat)

    def old_unit(t):
        t.switch(old)
        t.step("install", 1, restored, **fault)
        t.reboot()
        prior = t.persistent()
        t.switch(owl)
        t.step("install", 1, gate + str(t.app / "wlcp"))
        t.assertEqual(t.persistent(), prior)
    check("old-rollback-new-SD-keeps-existing-empty-directories", old_unit)
