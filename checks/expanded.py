"""Use the published 791 table generator with inert, locally generated inputs."""
import shlex


def render_expanded(g, p):
    read = g["wireless"] / "openwl-s2/assemble.py"
    source = read.read_text()
    # Execute just the row/table builder. Do not initialize the release build or read private files.
    body = source[source.index("rows = []\n"):source.index("control = once(once(")]
    sha, write, fw = g["sha"], g["write"], g["FW"]
    data, earlier = g["BASES"]["car"], g["BASES"]["test5"]
    stock = b'{"exec":"/eso/bin/apps/btstack"}\n'
    patched = b'{"exec":"/mnt/ota/btstack_wrap.sh"}\n'
    jars = ":".join("$BASE_DIR/lsd/jars/" + name + ".jar" for name in g["CAR_JARS"])
    lsd = ('BOOTCLASSPATH="$BOOTCLASSPATH -Xbootclasspath/p:' + jars + '"\n$J9 $VMOPTIONS\n').encode()
    data[g["LSD"]] = earlier[g["LSD"]] = lsd
    data[g["CONN"]], earlier[g["CONN"]] = stock, patched
    write(fw / "stock-boot", "$J9 $VMOPTIONS\n")
    (p / "payload").mkdir(parents=True)
    bt = {f"demo-{n}.conf": f"test {n}\n".encode() for n in range(7)}
    names = dict(JAR="first.jar", GUIDE="second.jar", AUDIO="third.jar", TILE="fourth.jar")
    env = dict(**names, sha=sha, q=shlex.quote, L=p, bt=bt, JXE=g["JXE"], PROFILE="791",
               jar=b"one", guide=b"two", audio=b"three", tile=b"four", fetch=b"fetch", FETCH_SHA=sha(b"fetch"),
               STEADY=write(fw / "bridge", b"updated\n"), STEADY_SHA=sha(b"updated\n"),
               core=b"core2", CORE155_SHA=sha(g["CORE155"]), supervisor=b"supervisor2",
               SUP155_SHA=sha(g["SUP155"]), wrap="new wrapper\n", OLD_WRAP=sha(earlier[g["WRAP"]]),
               CONN_STOCK=sha(stock), CONN_WRAP=sha(patched), BTSTACK=sha(b"bt\n"),
               UITUNE=(sha(b"allow-1"), sha(b"allow-2")))
    exec(compile(body, str(read), "exec"), env)
    assert len(env["keys"]) == 19 and env["keys"][-1] == "k18"
    for key, row in zip(env["keys"], env["rows"]):
        print("TARGET", key, row[0], flush=True)
    template = (g["source"] / "control.sh.in").read_text()
    control = template.replace("@TABLE@", env["table"]).replace("@ROOT@", g["folder"]).replace("@PROFILES@", "MU1367/791")
    build = "host-expanded-" + sha(control.encode())[:12]
    write(p / "control.sh", control.replace("@BUILD@", build))
    actions = (g["source"] / "actions.sh").read_text().replace("@ROOT@", g["folder"]).replace("/bin/ksh", g["shell"])
    write(p / "actions.sh", actions)
    merge = (g["owl"] / "merge-openwl.sh").read_text()
    for key, name in names.items():
        merge = merge.replace("@" + key + "@", name)
    write(p / "merge-openwl.sh", merge)
    write(p / "VERSION", build + "\n")
    write(p / "verify", b"host replaces this")
    checked = sorted(f for f in p.rglob("*") if f.is_file())
    write(p / "payload-check.sh", "".join('check "$P/%s" %s || return 1\n' %
          (f.relative_to(p), sha(f.read_bytes())) for f in checked))
