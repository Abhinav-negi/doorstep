"""Doorstep's engine: what a file is, how to install it, how to remove it. No UI here.

Nothing in inspect() or preview() ever runs the downloaded file. Only install() does.
"""
import configparser
import ctypes.util
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import tarfile
import tempfile
import urllib.parse
import urllib.request
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import gi

gi.require_version("GioUnix", "2.0")
from gi.repository import Gio, GioUnix, GLib  # noqa: E402

HOME = Path.home()
DATA = HOME / ".local/share/doorstep"
CACHE = HOME / ".cache/doorstep"
RECORDS = DATA / "installed.json"
ICONS = DATA / "icons"
APPS = HOME / "Applications"
OPT = HOME / ".local/opt"
BIN = HOME / ".local/bin"
MENU = HOME / ".local/share/applications"

LABELS = {
    "deb": ".deb app",
    "rpm": ".rpm app (gets converted)",
    "appimage": "Portable app",
    "flatpakref": "Flatpak app",
    "flatpak": "Flatpak app",
    "tar": "Ready-made app in an archive",
    "source": "Source code (needs building)",
    "script": "Installer script",
    "archive": "Archive, not an app",
    "other": "Added another way",
}
TAR = re.compile(r"\.(tar(\.(gz|xz|bz2|zst))?|tgz|txz|tbz2?|tzst)$", re.I)
PKG_NAME = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")
FLATPAK_ID = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)+$")
ENV = {**os.environ, "LC_ALL": "C.UTF-8"}


class Failure(Exception):
    """A problem in plain words. `fix` is a system package that would solve it."""

    def __init__(self, message, fix=None):
        super().__init__(message)
        self.fix = fix


@dataclass
class Package:
    path: Path
    kind: str
    name: str
    version: str = ""
    summary: str = ""
    size: int = 0
    status: str = "new"      # new | installed | update | older
    problem: str = ""        # set when it cannot be installed
    warning: str = ""        # shown before Install when the source needs a second look
    icon: str = ""
    pkgname: str = ""        # deb/rpm package name, or flatpak id
    top: str = ""            # the one folder everything in the archive sits in
    program: str = ""        # main program inside a ready-made archive
    builder: str = ""        # configure | cmake | make
    extras: list = field(default_factory=list)

    @property
    def id(self):
        if self.kind in ("deb", "rpm"):
            return f"pkg:{self.pkgname}"
        if self.kind in ("tar", "source"):
            return f"folder:{slug(self.name)}"
        if self.kind == "flatpakref":
            return f"flatpak:{self.pkgname}"
        return f"{self.kind}:{self.pkgname or slug(self.name)}"


# ---------- small helpers ----------

def out(*argv):
    """Run a read-only command; return (exit code, output)."""
    r = subprocess.run(argv, capture_output=True, text=True, errors="replace", env=ENV, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout + (r.stderr if r.returncode else "")


def shown(argv):
    """A command as the user would type it, with their home folder as ~ where that still works."""
    words = [shlex.quote(str(a)) for a in argv]
    return "$ " + " ".join("~" + w[len(str(HOME)):] if w.startswith(f"{HOME}/") else w for w in words)


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "app"


NOISE = {"linux", "linux64", "x86", "64", "x64", "amd64", "arm64", "aarch64", "gnu", "musl", "unknown", "64bit",
         "portable", "release", "stable", "latest", "all", "source", "src"}


def guess(filename):
    """'audacity-linux-4.0.2-x86_64.AppImage' -> ('Audacity', '4.0.2')"""
    stem = TAR.sub("", filename)
    stem = re.sub(r"\.(deb|rpm|appimage|flatpakref|flatpak|run|sh)$", "", stem, flags=re.I)
    m = re.search(r"(?<![a-z0-9.])v?(\d+(?:\.\d+)+)", stem, re.I)
    head = stem[:m.start()] if m and m.start() else stem
    words = [w for w in re.split(r"[-_ ]+", head) if w and w.lower() not in NOISE]
    name = " ".join(words) or stem
    return (name.capitalize() if name.islower() else name), (m.group(1) if m else "")


def kind_of(path):
    """Type by file name only; tar files are told apart later by looking inside."""
    name = path.name.lower()
    for ext, kind in ((".deb", "deb"), (".rpm", "rpm"), (".appimage", "appimage"), (".flatpakref", "flatpakref"),
                      (".flatpak", "flatpak"), (".run", "script"), (".sh", "script")):
        if name.endswith(ext):
            return kind
    return "tar" if TAR.search(name) else None


def short(version):
    """'1:1.150.0-1796795979' -> '1.150.0', the part people recognise."""
    return re.sub(r"^\d+:", "", version).split("-")[0].split("+")[0]


def compare(have, new):
    if not have:
        return "new"
    if not new or have == new:
        return "installed"
    return "update" if out("dpkg", "--compare-versions", new, "gt", have)[0] == 0 else "older"


def dpkg_version(pkgname):
    code, text = out("dpkg-query", "-W", "-f=${db:Status-Status} ${Version}", pkgname)
    return text.split(" ", 1)[1] if code == 0 and text.startswith("installed ") else ""


def read_desktop(text):
    cp = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",), comment_prefixes=("#",))
    cp.optionxform = str
    try:
        cp.read_string(text)
        return cp if cp.get("Desktop Entry", "Type", fallback="Application") == "Application" else None
    except configparser.Error:
        return None


# ---------- looking at a file ----------

def quick(path):
    """Instant answer from the file name, shown while inspect() works."""
    name, version = guess(path.name)
    return Package(path, kind_of(path), name, version, size=path.stat().st_size)


def inspect(path):
    path = Path(path).absolute()
    if not path.is_file():
        raise Failure("That file isn't there any more.")
    kind = kind_of(path)
    if not kind:
        raise Failure("Doorstep doesn't know this type of file.")
    pkg = quick(path)
    {"deb": _look_deb, "rpm": _look_rpm, "appimage": _look_appimage, "flatpakref": _look_flatpakref,
     "flatpak": lambda p: None, "script": lambda p: None, "tar": _look_tar}[kind](pkg)
    if kind != "deb" and kind != "rpm":
        rec = installed().get(pkg.id)
        if rec:
            pkg.status = compare(rec["version"] or "?", pkg.version)
        elif kind == "flatpakref" and not pkg.problem and out("flatpak", "info", pkg.pkgname)[0] == 0:
            pkg.status = "installed"
        if rec:
            pkg.icon = pkg.icon or rec.get("icon", "")
    if pkg.status == "older" and not pkg.problem:
        pkg.problem = "You already have a newer version of this app."
    return pkg


def _wrong_cpu(pkg, arch):
    here = {"x86_64": {"amd64", "x86_64"}, "aarch64": {"arm64", "aarch64"}}.get(platform.machine(), {arch})
    if arch not in here | {"all", "noarch", ""}:
        pkg.problem = f"This file is made for a different kind of computer ({arch}). Look for the {platform.machine()} download."


def _look_deb(pkg):
    code, text = out("dpkg-deb", "-f", str(pkg.path), "Package", "Version", "Architecture", "Description")
    f = dict(re.findall(r"^(\w+): (.*)$", text, re.M))
    if code or not PKG_NAME.match(f.get("Package", "")):
        pkg.problem = "This file is damaged or not finished downloading. Try downloading it again."
        return
    pkg.pkgname, pkg.version = f["Package"], f["Version"]
    pkg.summary = f.get("Description", "")
    pkg.status = compare(dpkg_version(pkg.pkgname), pkg.version)
    _wrong_cpu(pkg, f.get("Architecture", ""))
    _deb_face(pkg)


def _deb_face(pkg):
    """Friendly name and real icon from inside the .deb."""
    desktop, icons, room = None, {}, 20_000_000      # room: icon bytes kept in memory at most
    with subprocess.Popen(["dpkg-deb", "--fsys-tarfile", str(pkg.path)], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
                for m in tar:
                    if not m.isfile() or m.size > 2_000_000:
                        continue
                    if m.name.endswith(".desktop") and "share/applications/" in m.name and not desktop:
                        desktop = read_desktop(tar.extractfile(m).read().decode(errors="replace"))
                    elif re.search(r"share/(icons|pixmaps)/.*\.(png|svg)$", m.name) and m.size <= room:
                        room -= m.size
                        icons[m.name] = tar.extractfile(m).read()
        except tarfile.TarError:
            proc.kill()
    if not desktop:
        return
    entry = desktop["Desktop Entry"]
    pkg.name = entry.get("Name", pkg.name)
    pkg.summary = entry.get("Comment", pkg.summary)
    best = _best_icon([n for n in icons if Path(n).stem == entry.get("Icon")])
    if best:
        key = hashlib.sha1(icons[best]).hexdigest()
        target = CACHE / "icons" / (key + Path(best).suffix)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(icons[best])
        pkg.icon = str(target)


def _best_icon(names):
    def rank(n):
        size = re.search(r"/(\d+)x\d+", str(n))
        return (str(n).endswith(".svg"), int(size.group(1)) if size else 0)
    return max(names, key=rank, default=None)


def _look_rpm(pkg):
    code, text = out("rpm", "-qp", "--nosignature", "--qf", "%{NAME}\n%{VERSION}\n%{ARCH}\n%{SUMMARY}", str(pkg.path))
    lines = text.splitlines()
    if code or len(lines) < 4:
        pkg.problem = "This file is damaged or not finished downloading. Try downloading it again."
        return
    pkg.pkgname, pkg.version, pkg.summary = lines[0].lower().replace("_", "-"), lines[1], lines[3]
    pkg.name = lines[0].capitalize() if lines[0].islower() else lines[0]
    # alien adds its own "-2" style suffix, so compare only the upstream part
    pkg.status = compare(dpkg_version(pkg.pkgname).rsplit("-", 1)[0], pkg.version)
    _wrong_cpu(pkg, lines[2])


def _look_appimage(pkg):
    with open(pkg.path, "rb") as f:
        head = f.read(20)
    if head[:4] != b"\x7fELF":
        pkg.problem = "This file is damaged or not finished downloading. Try downloading it again."
        return
    _wrong_cpu(pkg, {62: "x86_64", 183: "aarch64", 3: "i386", 40: "armhf"}.get(int.from_bytes(head[18:20], "little"), ""))


# The whole address must match, so nothing is left for Flatpak to read differently.
FLATHUB = re.compile(r"https://(dl\.)?flathub\.org/[A-Za-z0-9._/-]*")


def _look_flatpakref(pkg):
    # GLib's parser is the one Flatpak uses: any other could see a different address in a crafted file.
    ref = GLib.KeyFile()

    def get(key):
        try:
            return ref.get_string("Flatpak Ref", key)
        except GLib.Error:
            return ""
    try:
        ref.load_from_file(str(pkg.path), GLib.KeyFileFlags.NONE)
    except GLib.Error:
        pass                                          # leaves it empty, caught just below
    pkg.pkgname = get("Name")
    if not FLATPAK_ID.fullmatch(pkg.pkgname) or not get("Url"):
        pkg.problem = "This Flatpak file is damaged. Try downloading it again."
        return
    pkg.name = re.sub(r"^Install ", "", get("Title") or pkg.name).split(" from ")[0]
    pkg.summary = get("Comment")
    # Installing also adds these places as app sources, so the user must see any that isn't Flathub.
    other = [u for u in dict.fromkeys((get("Url"), get("RuntimeRepo"))) if u and not FLATHUB.fullmatch(u)]
    if other:
        pkg.warning = (f"This app comes from {' and '.join(other)}, not from Flathub, the main Flatpak store. "
                       "Installing it also lets that place send you updates. Only continue if you trust it.")


TAR_LINE = re.compile(r"^(\S{10})\S* \S+ +\S+ \d{4}-\d\d-\d\d \d\d:\d\d (.*)$")
BUILDERS = (("configure", "configure"), ("CMakeLists.txt", "cmake"), ("Makefile", "make"), ("makefile", "make"),
            ("GNUmakefile", "make"))
OTHER_SOURCE = {"meson.build", "Cargo.toml", "go.mod", "configure.ac", "setup.py", "pyproject.toml", "package.json",
                "build.gradle", "pom.xml"}


def _look_tar(pkg):
    code, text = out("tar", "--numeric-owner", "--quoting-style=literal", "-tvf", str(pkg.path))
    if code:
        pkg.problem = "This archive is damaged or not finished downloading. Try downloading it again."
        return
    files = {}
    for line in text.splitlines():
        m = TAR_LINE.match(line)
        if m and m[1][0] == "-":
            files[m[2].removeprefix("./")] = "x" in m[1]
    tops = {f.split("/", 1)[0] if "/" in f else "" for f in files}
    pkg.top = tops.pop() if len(tops) == 1 else ""
    inside = {f[len(pkg.top) + 1:] if pkg.top else f: x for f, x in files.items()}

    for marker, builder in BUILDERS:
        if marker in inside:
            pkg.kind, pkg.builder = "source", builder
            return
    pkg.program = pick_program(inside, pkg.name)
    if OTHER_SOURCE & inside.keys() and not pkg.program.startswith("bin/"):
        pkg.kind = "source"
        pkg.problem = ("This is source code that needs a developer's own tools, so Doorstep can't build it. "
                       "Look for a .deb, AppImage or Flatpak download instead.")
    elif not pkg.program:
        pkg.kind = "archive"
        pkg.problem = "There's no app inside this archive, just files."


NOT_PROGRAMS = re.compile(r"(\.so(\.[\d.]+)?|\.(py|pl|js|node|png|svg|txt|md|a|o|desktop|html|json|xml|jar|1|dll|exe))$|"
                          r"(^|/)(chrome-sandbox|chrome_crashpad_handler|crash\w*|pingsender|(un)?install\w*|update\w*|setup)"
                          r"(\.sh)?$", re.I)


def pick_program(files, name):
    """The main program of an unpacked app: closest to the app's name, then closest to the top."""
    want = slug(name)

    def rank(f):
        p = Path(f)
        stem = slug(p.stem if p.suffix == ".sh" else p.name)
        return (stem == want, stem.startswith(want) or want.startswith(stem), str(p.parent) in (".", "bin"),
                p.suffix != ".sh", -len(p.parts))
    return max((f for f, x in files.items() if x and not NOT_PROGRAMS.search(f)), key=rank, default="")


# ---------- what will happen ----------

PROGRESS = ["-o", "APT::Status-Fd=1"]                  # makes apt print machine-readable progress lines


def apt_cmd(debs):
    return ["pkexec", "apt-get", "install", "-y", "--no-remove", *PROGRESS, "-o", "Dpkg::Options::=--force-confdef",
            "-o", "Dpkg::Options::=--force-confold", *map(str, debs)]


def build_cmds(builder, dest):
    jobs = f"-j{max(1, (os.cpu_count() or 2) - 2)}"
    if builder == "configure":
        return [["sh", "./configure", f"--prefix={dest}"], ["make", jobs], ["make", "install"]]
    if builder == "cmake":
        return [["cmake", "-S", ".", "-B", "doorstep-build", "-DCMAKE_BUILD_TYPE=Release",
                 f"-DCMAKE_INSTALL_PREFIX={dest}", f"-DCMAKE_INSTALL_RPATH={dest}/lib"],
                ["cmake", "--build", "doorstep-build", jobs], ["cmake", "--install", "doorstep-build"]]
    where = [f"PREFIX={dest}", f"prefix={dest}"]
    return [["make", jobs, *where], ["make", "install", *where]]


def flatpak_cmd(pkg):
    return ["flatpak", "install", "--user", "-y", "--or-update",
            "--from" if pkg.kind == "flatpakref" else "--bundle", str(pkg.path)]


def preview(pkg):
    """One plain sentence about what Install will do. For a .deb, asks apt with a dry run."""
    if pkg.problem:
        return pkg.problem
    if pkg.kind == "deb":
        code, text = out("apt-get", "install", "-s", "--no-remove", str(pkg.path))
        if code:
            pkg.problem = explain(["apt-get"], code, text)[0]
            return pkg.problem
        pkg.extras = [n for n in re.findall(r"^Inst (\S+)", text, re.M) if n != pkg.pkgname]
        more = (f" It also downloads {len(pkg.extras)} other part{'s' * (len(pkg.extras) > 1)} it needs: "
                f"{', '.join(pkg.extras[:4])}{'…' if len(pkg.extras) > 4 else ''}." if pkg.extras else "")
        return f"It gets installed for everyone on this computer and added to your app menu.{more} You'll be asked for your password."
    return {
        "rpm": "This was made for Fedora. Doorstep converts it for your system, then installs it. Most work, but some don't. You'll be asked for your password.",
        "appimage": "It gets copied to your Applications folder and added to your app menu. No password needed.",
        "flatpakref": f"{pkg.warning or 'It comes from Flathub, the main Flatpak store.'} Flatpak downloads the app and installs it just for you. No password needed.",
        "flatpak": "Flatpak installs the app just for you. No password needed. No store has checked this file, so only continue if you trust the site it came from.",
        "tar": "It gets unpacked into its own folder and added to your app menu, or set up as a command if it's a terminal tool. No password needed.",
        "source": "Your computer turns the code into a working app, in its own folder. This can take a while, and some projects need extra parts. No password needed.",
        "script": "This runs a script from the internet with full access to your files. Only continue if you trust the site it came from. It opens in a terminal so you can answer its questions, and Doorstep can't remove it later.",
    }[pkg.kind]


def commands(pkg):
    """The commands Install will run, for showing before the click."""
    f, d = str(pkg.path), OPT / slug(pkg.name)
    return {
        "deb": lambda: [apt_cmd([f])],
        "rpm": lambda: [["fakeroot", "alien", "--to-deb", f], apt_cmd([f"{pkg.pkgname}.deb"])],
        "appimage": lambda: [["cp", f, str(_appimage_target(pkg))], ["chmod", "+x", str(_appimage_target(pkg))]],
        "flatpakref": lambda: [flatpak_cmd(pkg)],
        "flatpak": lambda: [flatpak_cmd(pkg)],
        "tar": lambda: [["tar", "-xf", f, "-C", str(d)]],
        "source": lambda: [["tar", "-xf", f], *(build_cmds(pkg.builder, d) if pkg.builder else [])],
        "script": lambda: [["sh", f]],
        "archive": lambda: [],
    }[pkg.kind]()


# ---------- running commands ----------

class Job:
    """Runs commands, passing every line to on_line, every stage to on_step, and how far along (0 to 1) to on_part."""

    def __init__(self, on_line=print, on_step=print, on_part=lambda part: None):
        self.on_line, self.on_step, self.on_part = on_line, on_step, on_part
        self.proc, self.stopped, self.verb = None, False, "Installing…"

    def run(self, argv, cwd=None, env=None):
        if self.stopped:
            raise Failure("Stopped. Nothing was installed.")
        argv = [str(a) for a in argv]
        self.on_line(shown(argv))
        tail = deque(maxlen=300)
        try:
            self.proc = subprocess.Popen(argv, cwd=cwd, env={**ENV, **(env or {})}, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                         errors="replace", start_new_session=True)
        except FileNotFoundError:
            raise Failure(f"Doorstep needs “{argv[0]}” for this, and it isn't on your computer.", _provider(argv[0])) from None
        with self.proc as proc:
            for line in proc.stdout:
                if self.progress(line):
                    continue
                tail.append(line)
                self.on_line(line.rstrip("\n"))
        code, self.proc = proc.returncode, None
        if self.stopped:
            raise Failure("Stopped. Nothing was installed.")
        if code:
            raise Failure(*explain(argv, code, "".join(tail)))
        return "".join(tail)

    def progress(self, line):
        """Picks up progress. True for apt's status lines, which are numbers for programs, not for reading."""
        m = re.match(r"(pm|dl)status:[^:]*:([\d.]+):", line)
        if m:
            self.on_step("Downloading the parts it needs…" if m[1] == "dl" else self.verb)
            self.on_part(float(m[2]) / 100)
            return True
        m = re.match(r"\[ *(\d+)%\] ", line)          # cmake builds
        if m:
            self.on_part(int(m[1]) / 100)
        return re.match(r"(pm|dl|media)\w*:", line) is not None

    def stop(self):
        """Ends the current command. Never used on apt: killing it half way can break the system."""
        self.stopped = True
        if self.proc and self.proc.args[0] != "pkexec":
            os.killpg(self.proc.pid, signal.SIGTERM)


MISSING = (
    (r"no acceptable C compiler|No CMAKE_\w+_COMPILER could be found|gcc.*not found|C compiler test failed", "build-essential"),
    (r"(\S+?)(?:/\S+)? not found or too old", None),
    (r"No package '([^']+)' found", None),
    (r"Package '?([\w.+-]+?)'?,? (?:required by .*?)?(?:was )?not found", None),
    (r"fatal error: (\S+)\.h(?:pp)?: No such file", None),
    (r"Could NOT find (\w+)", None),
    (r"ERROR: (\S+) (?:requested but )?not found", None),
    (r"([\w.+-]+): (?:command )?not found", None),
)


def explain(argv, code, text):
    """Turn a failed command into (plain words, system package that would fix it)."""
    if argv[0] == "pkexec" and code in (126, 127):
        return "The password window was closed or the password wasn't accepted, so it stopped there.", None
    if re.search(r"Could not get lock|Unable to acquire the dpkg", text):
        return "Another installer or update is running right now. Wait for it to finish, then try again.", None
    if "No space left on device" in text:
        return "Your disk is full. Free up some space, then try again.", None
    if "apt-get" in argv:
        if re.search(r"unmet dependencies|held broken packages|not installable", text):
            return "This app needs parts that your version of Linux doesn't have. Look for an AppImage or Flatpak of it instead.", None
        if "Packages need to be removed" in text:
            return "Installing this would remove other apps you have, so Doorstep stopped.", None
        if re.search(r"Failed to fetch|Temporary failure resolving", text):
            return "The extra parts couldn't be downloaded. Check your internet, then try again.", None
    for pattern, package in MISSING:
        m = argv[0] in ("sh", "make", "cmake") and re.search(pattern, text)
        if m:
            what = package or m.group(1)
            fix = package or _provider(what)
            return f"Building stopped because a part is missing: {what}.", fix
    return "Something went wrong. Open “Commands” below to see the details.", None


def _provider(what):
    base = what.split("/")[0].lower()
    for name in (base, f"{base}-dev", f"lib{base}-dev", f"lib{base.removeprefix('lib')}-dev"):
        if PKG_NAME.match(name) and not dpkg_version(name) and out("apt-cache", "show", name)[0] == 0:
            return name
    return None


# ---------- records of what was installed ----------

def _records():
    try:
        return json.loads(RECORDS.read_text())
    except FileNotFoundError:
        return {}
    except ValueError:
        RECORDS.replace(RECORDS.with_suffix(".damaged"))
        return {}


def _save(records):
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = RECORDS.with_suffix(".tmp")
    tmp.write_text(json.dumps(records, indent=1))
    tmp.replace(RECORDS)


def _present(rec):
    if rec.get("package"):
        return bool(dpkg_version(rec["package"]))
    if rec.get("flatpak"):
        return out("flatpak", "info", "--user", rec["flatpak"])[0] == 0
    return any(Path(p).exists() for p in rec["paths"])


def installed():
    """Only what is still there: the user may have removed things another way."""
    return {k: r for k, r in _records().items() if _present(r)}


def _record(pkg, **how):
    records = _records()
    records[pkg.id] = {"kind": pkg.kind, "name": pkg.name, "version": pkg.version, "date": date.today().isoformat(),
                       "icon": pkg.icon, "paths": [], "desktop": "", "had_before": False, **how}
    _save(records)


def apps():
    """Every app the user added: through Doorstep, apt, Flatpak or by hand. Not the ones that came with the system."""
    found = installed()
    ours = {r["desktop"] for r in found.values()}
    packages = {r.get("package") for r in found.values()}
    flatpaks = {r.get("flatpak") for r in found.values()}
    menu = {}
    for info in Gio.AppInfo.get_all():
        path = info.get_filename()
        if info.should_show() and path not in ours and Path(path).exists() and not info.get_id().startswith("app.doorstep."):
            menu[path] = info

    # A menu file in the home folder can stand in for a system one with the same name.
    system = {p: p if p.startswith("/usr/") else f"/usr/share/applications/{Path(p).name}" for p in menu}
    owner = {}
    for line in out("dpkg-query", "-S", *set(system.values()))[1].splitlines() if menu else []:
        who, _, path = line.partition(": ")
        if path:
            owner[path] = who.split(", ")[0].split(":")[0]
    chosen = set(out("apt-mark", "showmanual")[1].split())
    versions = dict(re.findall(r"^(\S+) (\S+)$", out("dpkg-query", "-W", "-f=${Package} ${Version}\n")[1], re.M))

    for path, info in menu.items():
        rec = {"name": info.get_name(), "version": "", "date": "", "icon": "", "paths": [], "desktop": path,
               "had_before": False, "kind": "other", "summary": info.get_description() or ""}
        package, flatpak = owner.get(system[path]), info.get_string("X-Flatpak")
        if flatpak:
            if flatpak not in flatpaks and FLATPAK_ID.match(flatpak):
                found[f"flatpak:{flatpak}"] = {**rec, "kind": "flatpak", "flatpak": flatpak}
        elif package:
            if package in chosen and package not in packages and PKG_NAME.match(package):
                found.setdefault(f"pkg:{package}", {**rec, "kind": "deb", "package": package,
                                                    "version": versions.get(package, "")})
        elif not info.get_name().lower().startswith("uninstall"):
            found[f"menu:{path}"] = rec
    return found


def app_for(pkg):
    """What's on the computer for a file that is already installed. The file only says which app to look up:
    its own name and claims must never decide what Remove takes away."""
    return apps().get(pkg.id) or {"name": pkg.pkgname or pkg.name, "version": pkg.version, "kind": pkg.kind, "icon": "",
                                  "paths": [], "desktop": "", "summary": ""}


def removable(rec):
    return bool(rec.get("package") or rec.get("flatpak") or rec["paths"])


# ---------- installing ----------

def install(pkgs, job):
    """Install everything; returns [(package, Failure or None)]. All .deb/.rpm share one password prompt."""
    results = []
    system = [p for p in pkgs if p.kind in ("deb", "rpm")]
    if system:
        results += _install_system(system, job)
    for pkg in pkgs:
        if pkg in system:
            continue
        try:
            {"appimage": _install_appimage, "flatpakref": _install_flatpak, "flatpak": _install_flatpak,
             "tar": _install_tar, "source": _install_source}[pkg.kind](pkg, job)
            results.append((pkg, None))
        except Failure as e:
            results.append((pkg, e))
        except OSError as e:
            job.on_line(str(e))
            results.append((pkg, Failure("A file couldn't be written. Open “Commands” below to see the details.")))
    return results


def _install_system(pkgs, job):
    ours, results, ready = installed(), [], []
    with workspace() as tmp:
        for i, pkg in enumerate(pkgs):
            deb = pkg.path
            if pkg.kind == "rpm":
                job.on_step(f"Converting {pkg.name}…")
                box = tmp / str(i)
                box.mkdir()
                try:
                    job.run(["fakeroot", "alien", "--to-deb", pkg.path], cwd=box)
                    deb = next(box.glob("*.deb"))
                    pkg.pkgname = out("dpkg-deb", "-f", str(deb), "Package")[1].strip()
                except (Failure, StopIteration):
                    results.append((pkg, Failure(f"{pkg.name} couldn't be converted for your system.")))
                    continue
            had = ours[pkg.id]["had_before"] if pkg.id in ours else bool(dpkg_version(pkg.pkgname))
            ready.append((pkg, deb, had))
        if not ready:
            return results
        job.on_step("Installing. Your system will ask for your password…")
        try:
            job.run(apt_cmd([deb for _, deb, _ in ready]))
        except Failure as e:
            return results + [(pkg, e) for pkg, _, _ in ready]
    for pkg, _, had in ready:
        _record(pkg, package=pkg.pkgname, had_before=had, desktop=_deb_desktop(pkg.pkgname))
        results.append((pkg, None))
    return results


def _deb_desktop(pkgname):
    for line in out("dpkg", "-L", pkgname)[1].splitlines():
        if re.search(r"/share/applications/[^/]+\.desktop$", line):
            entry = read_desktop(Path(line).read_text(errors="replace")) if Path(line).is_file() else None
            if entry and entry.get("Desktop Entry", "NoDisplay", fallback="false") != "true":
                return line
    return ""


def install_fix(package, job):
    """Install one missing part from the system's own catalogue."""
    job.on_step(f"Installing {package}. Your system will ask for your password…")
    job.run(["pkexec", "apt-get", "install", "-y", "--no-remove", *PROGRESS, package])


def _install_appimage(pkg, job):
    target = _appimage_target(pkg)
    _check_free(pkg, target)
    job.on_step("Copying to your Applications folder…")
    job.run(["mkdir", "-p", APPS])
    new = target.with_suffix(".new")      # never overwrite a running app in place
    with workspace() as tmp:
        try:
            job.run(["cp", pkg.path, new])
            job.run(["chmod", "+x", new])
            job.on_step("Reading its name and icon…")
            job.run([new, "--appimage-extract"], cwd=tmp)
            job.run(["mv", new, target])
        finally:
            new.unlink(missing_ok=True)
        # Without the old FUSE 2 library, AppImages can still run by unpacking themselves first.
        args = "" if ctypes.util.find_library("fuse") else "--appimage-extract-and-run"
        job.on_step("Adding to your app menu…")
        desktop = menu_entry(pkg, target, tmp / "squashfs-root", args)
    _record(pkg, paths=[str(target), desktop, *_icon_path(pkg)], desktop=desktop)


def _appimage_target(pkg):
    return APPS / f"{slug(pkg.name)}.AppImage"


def _install_flatpak(pkg, job):
    def apps():
        return set(out("flatpak", "list", "--user", "--app", "--columns=application")[1].split())
    before = apps()
    job.on_step("Installing with Flatpak…")
    job.run(flatpak_cmd(pkg))
    app = pkg.pkgname or next(iter(apps() - before), "")
    if app:
        desktop = HOME / ".local/share/flatpak/exports/share/applications" / f"{app}.desktop"
        _record(pkg, flatpak=app, had_before=app in before and pkg.id not in _records(),
                desktop=str(desktop) if desktop.exists() else "")


def _install_tar(pkg, job):
    dest = OPT / slug(pkg.name)
    _check_free(pkg, dest)
    with workspace(OPT) as tmp:
        job.on_step("Unpacking…")
        _unpack(pkg, tmp, job)
        with replacing(dest):
            job.run(["mv", tmp / "in" / pkg.top, dest])
            program = dest / pkg.program
            if not program.is_file():
                raise Failure("The app inside this archive couldn't be found.")
            _finish_folder(pkg, dest, [program], job)


def _install_source(pkg, job):
    dest = OPT / slug(pkg.name)
    _check_free(pkg, dest)
    with workspace() as tmp:
        job.on_step("Unpacking…")
        _unpack(pkg, tmp, job)
        src = tmp / "in" / pkg.top
        *build, put = build_cmds(pkg.builder, dest)
        env = {"LDFLAGS": f"-Wl,-rpath,{dest}/lib"}
        for cmd, text in zip(build, ["Getting ready to build…", "Building. This can take a while…"][-len(build):]):
            job.on_step(text)
            job.run(cmd, cwd=src, env=env)
        job.on_step("Putting it in its own folder…")
        with replacing(dest):
            job.run(put, cwd=src, env=env)
            programs = sorted(p for p in dest.glob("bin/*") if p.is_file() and os.access(p, os.X_OK))
            if not dest.is_dir() or not any(dest.iterdir()):
                raise Failure("It was built, but the project doesn't support a normal install, so nothing was added.")
            _finish_folder(pkg, dest, programs, job)


def _unpack(pkg, tmp, job):
    where = tmp / "in"
    where.mkdir()
    # GNU tar drops leading "/" and refuses ".." paths, so nothing can land outside `where`.
    job.run(["tar", "-xf", pkg.path, "-C", where, "--no-same-owner"])
    job.run(["chmod", "-R", "u+rwX", where])


def _finish_folder(pkg, dest, programs, job):
    """Menu entry for apps with a window, a command in ~/.local/bin for everything."""
    main = next((p for p in programs if slug(p.name) == slug(pkg.name)), programs[0] if programs else None)
    desktop = ""
    if main and (_find_desktop(dest) or _find_icon(dest, "")):
        job.on_step("Adding to your app menu…")
        desktop = menu_entry(pkg, main, dest)
    BIN.mkdir(parents=True, exist_ok=True)
    links = []
    for program in programs:
        link = BIN / program.name
        if link.is_symlink() and link.resolve().is_relative_to(dest):
            link.unlink()
        if os.path.lexists(link):
            job.on_line(f"# kept your existing “{link.name}” command")
            continue
        job.run(["ln", "-s", program, link])
        links.append(str(link))
    _record(pkg, paths=[str(dest), *links, *([desktop] if desktop else []), *_icon_path(pkg)], desktop=desktop,
            commands=[Path(x).name for x in links])


def _icon_path(pkg):
    return [pkg.icon] if pkg.icon and Path(pkg.icon).parent == ICONS else []


def _check_free(pkg, target):
    """Never replace something Doorstep didn't put there."""
    if os.path.lexists(target) and str(target) not in _records().get(pkg.id, {}).get("paths", []):
        raise Failure(f"You already have “{target.name}” in {target.parent}, and Doorstep didn't put it there. Nothing was changed.")


@contextmanager
def workspace(parent=CACHE):
    parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".doorstep-", dir=parent))
    try:
        yield tmp
    finally:
        _wipe(tmp)


@contextmanager
def replacing(dest):
    """Swap in a new folder; the old one comes back if anything fails."""
    old = dest.with_name(f".{dest.name}.doorstep-old")
    if dest.exists():
        _wipe(old)
        dest.rename(old)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        yield
    except BaseException:
        _wipe(dest)
        if old.exists():
            old.rename(dest)
        raise
    _wipe(old)


def _wipe(folder):
    if folder.is_dir():
        subprocess.run(["chmod", "-R", "u+rwX", str(folder)], check=False, capture_output=True)
        shutil.rmtree(folder)


# ---------- app menu entries ----------

def _find_desktop(root):
    for f in sorted(root.rglob("*.desktop"), key=lambda p: len(p.parts)):
        if f.is_file() and f.resolve().is_relative_to(root.resolve()):
            entry = read_desktop(f.read_text(errors="replace"))
            if entry and entry.has_option("Desktop Entry", "Exec"):
                return entry
    return None


def _find_icon(root, wanted):
    inside = [p for ext in ("png", "svg") for p in root.rglob(f"*.{ext}")
              if p.is_file() and p.resolve().is_relative_to(root.resolve())]
    exact = _best_icon([p.resolve() for p in inside if wanted and p.stem == Path(wanted).stem])
    if exact:
        return exact
    likely = [p for p in inside if re.search(r"icon|logo", p.stem, re.I) or slug(p.stem) in slug(root.name)]
    return max(likely, key=lambda p: p.stat().st_size, default=None)


def _quote(path):
    return '"' + re.sub(r'(["`$\\])', r"\\\1", str(path)).replace("%", "%%") + '"'


def menu_entry(pkg, program, root, args=""):
    """Write the app-menu file, based on the app's own one when it has one. Returns its path."""
    cp = _find_desktop(root) or read_desktop("[Desktop Entry]\nType=Application\n")
    main = cp["Desktop Entry"]
    main.setdefault("Name", pkg.name)
    pkg.summary = main.get("Comment", pkg.summary)
    icon = _find_icon(root, main.get("Icon", ""))
    if icon:
        ICONS.mkdir(parents=True, exist_ok=True)
        target = ICONS / f"{pkg.kind}-{slug(pkg.name)}{icon.suffix}"
        shutil.copyfile(icon, target)
        pkg.icon = str(target)
    main["Icon"] = pkg.icon or "application-x-executable"
    for section in cp.sections():
        for key in ("TryExec", "DBusActivatable", "Path"):
            cp.remove_option(section, key)
        if section == "Desktop Entry" or cp.has_option(section, "Exec"):
            words = cp.get(section, "Exec", fallback="").split()
            while words and (words[0] == "env" or re.match(r"\w+=", words[0])):
                words.pop(0)
            cp[section]["Exec"] = " ".join([_quote(program), *([args] if args else []), *words[1:]])
    MENU.mkdir(parents=True, exist_ok=True)
    path = MENU / f"doorstep-{pkg.kind}-{slug(pkg.name)}.desktop"
    with open(path, "w") as f:
        cp.write(f, space_around_delimiters=False)
    return str(path)


# ---------- removing ----------

def also_removed(rec):
    """Other system packages that would go too. Shown before the user confirms."""
    if not rec.get("package"):
        return []
    text = out("apt-get", "remove", "-s", rec["package"])[1]
    others = [n for n in re.findall(r"^Remv (\S+)", text, re.M) if n != rec["package"]]
    # "gnome" and friends hold the desktop together: without them, a later clean-up would take it apart.
    if {"gnome", "gnome-core", "gnome-shell", "gnome-session", "gdm3", "network-manager", "sudo"} & {*others, rec["package"]}:
        raise Failure("This one belongs to your desktop, so Doorstep won't remove it.")
    return others


def remove(key, rec, job):
    job.verb = "Removing…"
    job.on_step(f"Removing {rec['name']}…")
    if rec.get("package"):
        job.on_step("Your system will ask for your password…")
        job.run(["pkexec", "apt-get", "remove", "-y", *PROGRESS, rec["package"]])
    elif rec.get("flatpak"):
        where = "--user" if out("flatpak", "info", "--user", rec["flatpak"])[0] == 0 else "--system"
        job.run(["flatpak", "uninstall", where, "-y", rec["flatpak"]])
    for p in map(Path, _records().get(key, {}).get("paths", [])):
        # The record is a plain file anyone could edit: only ever delete from Doorstep's own places.
        if p.parent not in (APPS, OPT, BIN, MENU, ICONS) or ".." in p.parts:
            continue
        if p.parent == BIN and not p.is_symlink():
            continue
        job.on_line(f"$ rm -r {shlex.quote(str(p))}")
        if p.is_dir() and not p.is_symlink():
            _wipe(p)
        else:
            p.unlink(missing_ok=True)
    records = _records()
    records.pop(key, None)
    _save(records)


# ---------- scripts and links ----------

def run_script(pkg):
    """In a real terminal, so the user can read it and answer questions."""
    with open(pkg.path, "rb") as f:
        direct = f.read(4)[:2] == b"#!" or f.seek(0) == 0 and f.read(4) == b"\x7fELF"
    if direct:
        pkg.path.chmod(pkg.path.stat().st_mode | 0o100)
    start = '"$0"' if direct else 'sh "$0"'
    subprocess.Popen(["x-terminal-emulator", "-e", "bash", "-c",
                      f'{start}; echo; read -rp "Finished. Press Enter to close this window."', str(pkg.path)],
                     cwd=pkg.path.parent, start_new_session=True)


def download(url, folder, job, on_fraction):
    """Save a package from an https link. Returns its path; never installs."""
    if urllib.parse.urlsplit(url).scheme != "https":
        raise Failure("Please use a link that starts with https://")
    job.on_step("Connecting…")
    part = None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=30) as r:
            if urllib.parse.urlsplit(r.geturl()).scheme != "https":
                raise Failure("That link leads to an unprotected address, so Doorstep stopped.")
            name = r.headers.get_filename() or urllib.parse.unquote(urllib.parse.urlsplit(r.geturl()).path)
            name = re.sub(r"[^\w.+ ()-]", "_", os.path.basename(name)).lstrip(".")
            if not kind_of(Path(name)):
                raise Failure("That link isn't a direct download of a Linux app. On the website, right-click the download button and copy its link.")
            target, n = folder / name, 1
            while target.exists():
                target, n = folder / f"{n}-{name}", n + 1
            total, done = int(r.headers.get("Content-Length") or 0), 0
            job.on_step(f"Downloading {name}…")
            part = target.with_name(target.name + ".part")
            with open(part, "wb") as f:
                while chunk := r.read(1 << 18):
                    if job.stopped:
                        raise Failure("Download stopped.")
                    f.write(chunk)
                    done += len(chunk)
                    on_fraction(done / total if total else None)
            if total and done != total:
                raise Failure("The download was cut off. Try again.")
            part.rename(target)
            return target
    except (OSError, ValueError) as e:
        job.on_line(str(e))
        raise Failure("The download didn't work. Check the link and your internet, then try again.") from None
    finally:
        if part:
            part.unlink(missing_ok=True)
