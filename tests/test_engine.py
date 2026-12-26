"""Self-check for the engine. Uses a throwaway home folder and dummy packages: python3 tests/test_engine.py"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REAL_HOME = Path.home()
tmp = Path(tempfile.mkdtemp(prefix="doorstep-test-"))
os.environ["HOME"] = str(tmp / "home")
(tmp / "home").mkdir()
(tmp / "shims").mkdir()
os.environ["PATH"] = f"{tmp / 'shims'}:{os.environ['PATH']}"
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
import engine as e  # noqa: E402  (HOME must be set first)

ICON = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><rect width="8" height="8" fill="#5a8fe0"/></svg>'
DESKTOP = "[Desktop Entry]\nType=Application\nName={0}\nComment=A test app\nExec=env A=1 {1} --flag %F\nIcon={1}\nTryExec=nope\n"


def make_deb(folder, name="doorstep-test", version="1.0", arch="all", depends=""):
    root = folder / f"{name}-{version}-root"
    (root / "DEBIAN").mkdir(parents=True)
    (root / "usr/share/applications").mkdir(parents=True)
    (root / "usr/share/icons/hicolor/scalable/apps").mkdir(parents=True)
    (root / "usr/bin").mkdir(parents=True)
    (root / f"usr/bin/{name}").write_text("#!/bin/sh\necho hello\n")
    (root / f"usr/bin/{name}").chmod(0o755)
    (root / "DEBIAN/control").write_text(
        f"Package: {name}\nVersion: {version}\nArchitecture: {arch}\nMaintainer: Test <t@example.com>\n"
        + (f"Depends: {depends}\n" if depends else "") + "Description: Dummy package for testing Doorstep\n")
    (root / f"usr/share/applications/{name}.desktop").write_text(DESKTOP.format("Doorstep Test", name))
    (root / f"usr/share/icons/hicolor/scalable/apps/{name}.svg").write_text(ICON)
    deb = folder / f"{name}_{version}_{arch} (1).deb"     # browsers add " (1)"
    subprocess.run(["dpkg-deb", "--root-owner-group", "--build", root, deb], check=True, capture_output=True)
    shutil.rmtree(root)
    return deb


def make_tar(folder, filename, files):
    root = folder / "tarroot"
    for rel, (text, mode) in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
        (root / rel).chmod(mode)
    subprocess.run(["tar", "-caf", folder / filename, "-C", root, *os.listdir(root)], check=True)
    shutil.rmtree(root)
    return folder / filename


def ok(results):
    assert all(err is None for _, err in results), results


def main():
    dl = tmp / "dl"
    dl.mkdir()
    log = []
    job = e.Job(log.append, lambda s: None)

    # names and versions from file names
    for filename, want in {
        "audacity-linux-4.0.2-x86_64.AppImage": ("Audacity", "4.0.2"),
        "LocalSend-1.18.2-linux-x86-64.deb": ("LocalSend", "1.18.2"),
        "ffmpeg-9.1.tar.xz": ("Ffmpeg", "9.1"),
        "node-v22.3.0-linux-x64.tar.xz": ("Node", "22.3.0"),
        "Some_App.AppImage": ("Some App", ""),
        "1.2.3.tar.gz": ("1.2.3", "1.2.3"),
    }.items():
        assert e.guess(filename) == want, (filename, e.guess(filename))

    # .deb: details, real icon, dry run, wrong computer, missing parts, damaged file
    deb = e.inspect(make_deb(dl))
    assert (deb.pkgname, deb.version, deb.name, deb.status) == ("doorstep-test", "1.0", "Doorstep Test", "new"), deb
    assert deb.icon.endswith(".svg") and Path(deb.icon).read_text() == ICON
    assert "password" in e.preview(deb) and not deb.problem, deb.problem
    assert "different kind" in e.inspect(make_deb(dl, "doorstep-arm", arch="arm64")).problem
    needy = e.inspect(make_deb(dl, "doorstep-needy", depends="no-such-package-xyz"))
    assert "parts" in e.preview(needy) and needy.problem
    (dl / "broken.deb").write_text("not a deb")
    assert "damaged" in e.inspect(dl / "broken.deb").problem

    # a file posing as a system package you have must not lead to Remove taking that package away
    fake = e.inspect(make_deb(dl, "bash", version=e.dpkg_version("bash")))
    assert fake.status == "installed" and fake.name == "Doorstep Test"
    rec = e.app_for(fake)
    assert rec["name"] == "bash" and not e.removable(rec) and not rec.get("package"), rec

    # pkexec is replaced by a stand-in: check one prompt per batch, absolute paths, and the cancelled case
    shim = tmp / "shims/pkexec"
    shim.write_text(f'#!/bin/sh\necho "$@" >> {tmp}/pkexec.log\nexit 126\n')
    shim.chmod(0o755)
    second = e.inspect(make_deb(dl, "doorstep-second"))
    results = e.install([deb, second], job)
    assert all("password" in str(err) for _, err in results) and len(results) == 2
    calls = (tmp / "pkexec.log").read_text().splitlines()
    assert len(calls) == 1 and str(deb.path) in calls[0] and "--no-remove" in calls[0]
    assert e.installed() == {}

    # apt's progress numbers move the bar and stay out of the log
    shim.write_text("#!/bin/sh\necho 'dlstatus:1:50.0:Retrieving'\necho 'Unpacking x'\necho 'pmstatus:x:75.5:Installing x'\nexit 126\n")
    parts, lines = [], []
    e.install([deb], e.Job(lines.append, lambda s: None, parts.append))
    assert parts == [0.5, 0.755] and lines[1:] == ["Unpacking x"], (parts, lines)

    # ready-made archive: own folder, menu entry, command, update, remove
    def app(version):
        return make_tar(dl, f"cool-tool-{version}-linux-x64.tar.gz", {
            "cool-tool/bin/cool-tool": (f"#!/bin/sh\necho {version}\n", 0o755), "cool-tool/lib/x.so": ("", 0o755),
            "cool-tool/cool-tool.desktop": (DESKTOP.format("Cool Tool", "cool-tool"), 0o644),
            "cool-tool/icons/cool-tool.svg": (ICON, 0o644)})
    tool = e.inspect(app("1.0"))
    assert (tool.kind, tool.program, tool.name) == ("tar", "bin/cool-tool", "Cool tool"), tool
    ok(e.install([tool], job))
    entry = Path(e.installed()[tool.id]["desktop"])
    assert f'Exec="{e.OPT}/cool-tool/bin/cool-tool" --flag %F' in entry.read_text(), entry.read_text()
    assert "TryExec" not in entry.read_text()
    subprocess.run(["desktop-file-validate", entry], check=True)
    assert e.inspect(tool.path).status == "installed"
    newer = e.inspect(app("2.0"))
    assert newer.status == "update"
    ok(e.install([newer], job))
    assert e.out(str(e.BIN / "cool-tool"))[1] == "2.0\n"
    assert e.inspect(tool.path).status == "older"
    e.remove(newer.id, e.installed()[newer.id], job)
    assert not entry.exists() and not (e.OPT / "cool-tool").exists() and not os.path.lexists(e.BIN / "cool-tool")

    # things the user already has are never replaced
    (e.OPT / "cool-tool").mkdir()
    (e.OPT / "cool-tool/mine").write_text("keep me")
    _, err = e.install([tool], job)[0]
    assert "didn't put it there" in str(err) and (e.OPT / "cool-tool/mine").read_text() == "keep me"

    # source code: build, keep the user's own command of the same name, failed rebuild keeps the old one, remove
    configure = '#!/bin/sh\nfor a in "$@"; do case $a in --prefix=*) echo "P=${a#--prefix=}" > conf.mk;; esac; done\n'
    makefile = "include conf.mk\nall:\n\techo built\ninstall:\n\tmkdir -p $(P)/bin\n\tcp prog $(P)/bin/mytool\n\tchmod +x $(P)/bin/mytool\n"
    (e.BIN / "mytool").write_text("users own")
    files = {"mytool-1.0/configure": (configure, 0o755), "mytool-1.0/Makefile": (makefile, 0o644),
             "mytool-1.0/prog": ("#!/bin/sh\necho ok\n", 0o644)}
    src = e.inspect(make_tar(dl, "mytool-1.0.tar.xz", files))
    assert (src.kind, src.builder) == ("source", "configure")
    ok(e.install([src], job))
    assert e.out(str(e.OPT / "mytool/bin/mytool"))[1] == "ok\n" and (e.BIN / "mytool").read_text() == "users own"
    files["mytool-1.0/Makefile"] = ("all:\n\techo x\ninstall:\n\tfalse\n", 0o644)
    _, err = e.install([e.inspect(make_tar(dl, "mytool-2.0.tar.xz", files))], job)[0]
    assert err and (e.OPT / "mytool/bin/mytool").exists()
    e.remove(src.id, e.installed()[src.id], job)
    assert not (e.OPT / "mytool").exists() and (e.BIN / "mytool").read_text() == "users own"

    # a missing part is named, with the package that has it
    files["mytool-1.0/configure"] = ("#!/bin/sh\necho 'fatal error: zzip/zzip.h: No such file or directory'\nexit 1\n", 0o755)
    _, err = e.install([e.inspect(make_tar(dl, "needs-3.0.tar.xz", files))], job)[0]
    assert "zzip" in str(err), err

    # archives that aren't apps, and ones Doorstep can't build
    assert e.inspect(make_tar(dl, "photos.tar.gz", {"photos/a.jpg": ("x", 0o644)})).kind == "archive"
    assert "can't build" in e.inspect(make_tar(dl, "r-1.0.tar.gz", {"r/Cargo.toml": ("", 0o644)})).problem

    # a tampered record can't make Remove delete other things
    precious = tmp / "home/Documents"
    precious.mkdir()
    e._save({"x": {"kind": "tar", "name": "x", "paths": [str(precious), str(e.OPT / ".." / "share")]}})
    e.remove("x", e._records()["x"], job)
    assert precious.exists() and e.DATA.exists()

    # Flatpak: a source that isn't Flathub is named before installing, lookalikes included
    def ref(url):
        f = dl / "app.flatpakref"
        f.write_text(f"[Flatpak Ref]\nName=org.example.App\nTitle=App\nUrl={url}\nRuntimeRepo=https://dl.flathub.org/repo/flathub.flatpakrepo\n")
        return e.inspect(f)
    assert not ref("https://dl.flathub.org/repo/").warning
    assert "flathub.org.evil.example" in e.preview(ref("https://flathub.org.evil.example/repo"))
    assert "evilflathub.org" in e.preview(ref("https://evilflathub.org/repo"))
    for sneaky in ("http://dl.flathub.org/repo/", "https://dl.flathub.org\\@evil.example/", "https://dl.flathub.org@evil.example/",
                   "https://dl.flathub.org/repo/\nUrl=https://evil.example/", "https://evil.example/\nurl=https://dl.flathub.org/"):
        assert ref(sneaky).warning or ref(sneaky).problem, sneaky

    # links: only https
    try:
        e.download("http://example.com/a.deb", dl, job, lambda f: None)
        raise AssertionError("http was accepted")
    except e.Failure:
        pass

    assert not list(e.CACHE.glob(".doorstep-*")) and not list(e.OPT.glob(".*")), "left temp files behind"
    print("All engine checks passed.")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(tmp)
