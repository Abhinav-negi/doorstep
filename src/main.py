#!/usr/bin/python3
"""Doorstep's window. Everything that touches packages lives in engine.py."""
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GioUnix", "2.0")
from gi.repository import Adw, Gdk, Gio, GioUnix, GLib, Gtk, Pango  # noqa: E402

import engine  # noqa: E402

APP_ID = "app.doorstep.Doorstep"
HERE = Path(__file__).resolve().parent
DOWNLOADS = Path(GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD) or Path.home() / "Downloads")
AUTOSTART = Path(GLib.get_user_config_dir()) / "autostart" / f"{APP_ID}.desktop"
SYMBOLS = {"deb": "package-x-generic-symbolic", "rpm": "package-x-generic-symbolic",
           "appimage": "application-x-executable-symbolic", "flatpak": "view-app-grid-symbolic",
           "flatpakref": "view-app-grid-symbolic", "script": "text-x-generic-symbolic",
           "source": "applications-engineering-symbolic"}
looking = ThreadPoolExecutor(max_workers=2)


def later(work, done, pool=looking):
    """Run work() off the window's thread, then done(result or Failure) back on it."""
    def go():
        try:
            result = work()
        except engine.Failure as e:
            result = e
        except Exception as e:  # a bug must show up as a message, not a window stuck on "working"
            print(repr(e), file=sys.stderr)
            result = engine.Failure("Something unexpected went wrong. Nothing more was changed.")
        GLib.idle_add(lambda: done(result) and False)
    pool.submit(go) if pool else threading.Thread(target=go).start()


def label(text="", *classes, **props):
    return Gtk.Label(label=text, css_classes=list(classes), **props)


def column(*children, spacing=6, **props):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing, **props)
    for child in children:
        box.append(child)
    return box


def row(*children, spacing=12, **props):
    box = Gtk.Box(spacing=spacing, **props)
    for child in children:
        box.append(child)
    return box


def picture(kind, icon, size, desktop=""):
    """The app's real icon, or a soft coloured tile for its type."""
    if icon and Path(icon).exists():
        return Gtk.Image(file=icon, pixel_size=size)
    info = GioUnix.DesktopAppInfo.new_from_filename(desktop) if desktop and Path(desktop).exists() else None
    if info and info.get_icon():
        return Gtk.Image(gicon=info.get_icon(), pixel_size=size)
    return Gtk.Image(icon_name=SYMBOLS.get(kind, "package-x-generic-symbolic"), pixel_size=size // 2,
                     css_classes=["tile", kind, "big" if size > 60 else "small"],
                     width_request=size, height_request=size, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)


def grid(opened):
    """Fills the window: one column when narrow, up to five when wide."""
    flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, min_children_per_line=1,
                       max_children_per_line=5, column_spacing=10, row_spacing=10, valign=Gtk.Align.START)
    flow.connect("child-activated", lambda f, child: opened(child))
    return flow


class Card(Gtk.FlowBoxChild):
    """An app in a grid: picture, name, one quiet line. `ends` go on the right."""

    def __init__(self, image, name, detail, *ends):
        super().__init__()
        texts = column(label(name, "heading", xalign=0, ellipsize=Pango.EllipsizeMode.END, width_chars=12,
                             max_width_chars=24),
                       label(detail, "caption", "dim-label", xalign=0, ellipsize=Pango.EllipsizeMode.END, width_chars=12,
                             max_width_chars=24),
                       spacing=2, hexpand=True)
        box = row(image, texts, *ends, spacing=14, css_classes=["appcard"])
        for w in (image, texts, *ends):
            w.set_valign(Gtk.Align.CENTER)
        self.set_child(box)


class TaskPage(Adw.NavigationPage):
    """A page about one or more apps that can run a job and show clearly how it's going."""

    def __init__(self, win, title, facts=()):
        super().__init__(title=title)
        self.win, self.job, self.lines, self.doing, self.part = win, None, [], "", None
        self.hero = column()
        self.facts = row(homogeneous=True, halign=Gtk.Align.CENTER, spacing=24, visible=bool(facts))
        for name, value in facts:
            self.facts.append(column(label(name, "caption", "dim-label"),
                                     label(value, "heading", wrap=True, justify=Gtk.Justification.CENTER), spacing=2))
        self.note_title = label("", "heading", xalign=0, hexpand=True)
        self.note_text = label("", xalign=0, wrap=True)
        self.note = column(self.note_title, self.note_text, spacing=4, css_classes=["note"])
        self.main = Gtk.Button(css_classes=["pill", "suggested-action"])
        self.main.connect("clicked", lambda b: self.main_clicked())
        self.other = Gtk.Button(css_classes=["pill"], visible=False)
        self.other.connect("clicked", lambda b: self.other_clicked())
        self.buttons = row(self.main, self.other, halign=Gtk.Align.CENTER)

        self.step, self.clock = label("", "heading", xalign=0, hexpand=True, wrap=True), label("", "dim-label", "numeric")
        self.bar = Gtk.ProgressBar()
        self.stop = Gtk.Button(label="Stop", halign=Gtk.Align.CENTER, css_classes=["pill"])
        self.stop.connect("clicked", lambda b: (b.set_sensitive(False), self.on_step("Stopping…"), self.job.stop()))
        self.working = column(column(row(Adw.Spinner(width_request=22, height_request=22), self.step, self.clock),
                                     self.bar, spacing=14, css_classes=["note"]), self.stop, spacing=18, visible=False)

        self.log = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                css_classes=["log"], top_margin=12, bottom_margin=12, left_margin=14, right_margin=14)
        self.scroll = Gtk.ScrolledWindow(child=self.log, min_content_height=200, max_content_height=340,
                                         propagate_natural_height=True, css_classes=["logbox"], margin_top=8)
        self.commands = Gtk.Expander(label="Commands", child=self.scroll, visible=False)

        page = column(self.hero, self.facts, self.note, self.buttons, self.working, self.commands, spacing=20,
                      margin_top=18, margin_bottom=28, margin_start=28, margin_end=28)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=page, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)

    def draw_hero(self, images, name, summary=""):
        while child := self.hero.get_first_child():
            self.hero.remove(child)
        self.hero.append(row(*images, halign=Gtk.Align.CENTER))
        self.hero.append(label(name, "title-1", wrap=True, justify=Gtk.Justification.CENTER))
        if summary and summary != name:
            self.hero.append(label(summary, "dim-label", wrap=True, justify=Gtk.Justification.CENTER))

    def say(self, title, text, style=""):
        self.note_title.set_label(title)
        self.note_text.set_label(text)
        self.note.set_css_classes(["note", *([style] if style else [])])

    def offer(self, main="", other="", danger=False):
        """Which buttons to show. An empty name hides that button."""
        for button, text in ((self.main, main), (self.other, other)):
            button.set_label(text)
            button.set_visible(bool(text))
        self.other.set_css_classes(["pill", *(["remove"] if danger else [])])

    # ----- while something runs

    def start(self, doing, work, done, can_stop=False):
        """Show that it's working, run work(job) in the background, then done(result)."""
        app = self.win.app
        if app.task:
            return self.win.toast(f"{app.task.doing} first. Try again when that's finished.")
        self.doing, self.part, self.began = doing, None, GLib.get_monotonic_time()
        self.job = engine.Job(self.lines.append, lambda s: GLib.idle_add(self.on_step, s),
                              lambda part: GLib.idle_add(self.on_part, part))
        self.log.get_buffer().set_text("")
        self.on_step(f"{doing}…")
        self.stop.set_visible(can_stop)
        self.stop.set_sensitive(True)
        self.commands.set_visible(True)
        for w, shown in ((self.note, False), (self.buttons, False), (self.working, True)):
            w.set_visible(shown)
        app.set_task(self)
        ticker = GLib.timeout_add(100, self.tick)

        def finished(result):
            GLib.source_remove(ticker)
            self.tick()
            for w, shown in ((self.note, True), (self.buttons, True), (self.working, False)):
                w.set_visible(shown)
            done(result)
            app.set_task(None)
            if not self.win.is_active():
                app.notify_user("done", self.note_title.get_label(), self.note_text.get_label())
            self.win.task_ended()
        later(lambda: work(self.job), finished, pool=None)

    def on_step(self, text):
        if text != self.step.get_label():
            self.step.set_label(text)
            self.part = None                          # a new stage: unknown until it reports
        return False

    def on_part(self, part):
        self.part = part
        return False

    def tick(self):
        """Ten times a second: move the bar, the clock, and any waiting output into the log."""
        if self.part is None:
            self.bar.pulse()
        else:
            self.bar.set_fraction(min(self.part, 1))
        seconds = (GLib.get_monotonic_time() - self.began) // 1_000_000
        self.clock.set_label(f"{seconds // 60}:{seconds % 60:02}" if seconds > 2 else "")
        if self.lines:
            count = len(self.lines)
            text = "\n".join(self.lines[:count]) + "\n"
            del self.lines[:count]
            buf = self.log.get_buffer()
            buf.insert(buf.get_end_iter(), text)
            adj = self.scroll.get_vadjustment()
            GLib.idle_add(lambda: adj.set_value(adj.get_upper()) and False)
        return True


class InstallPage(TaskPage):
    """One downloaded package, or several at once: what it is, what will happen, Install."""

    def __init__(self, win, pkgs):
        one = pkgs[0] if len(pkgs) == 1 else None
        super().__init__(win, one.name if one else f"{len(pkgs)} apps",
                         [("Version", engine.short(one.version) or "Not given"), ("Size", GLib.format_size(one.size)),
                          ("Type", engine.LABELS[one.kind])] if one else [])
        self.pkgs, self.fix, self.desktop = pkgs, None, ""
        self.draw()
        self.say("What will happen", "Checking…")
        self.offer()
        later(lambda: [engine.preview(p) for p in pkgs], self.checked)

    def draw(self):
        if len(self.pkgs) == 1:
            p = self.pkgs[0]
            return self.draw_hero([picture(p.kind, p.icon, 96)], p.name, p.summary)
        self.draw_hero([picture(p.kind, p.icon, 56) for p in self.pkgs[:6]], self.get_title(),
                       ", ".join(p.name for p in self.pkgs))

    def checked(self, notes):
        if isinstance(notes, engine.Failure):
            return self.say("Sorry", str(notes), "bad")
        if len(self.pkgs) == 1:
            p = self.pkgs[0]
            if p.problem:
                return self.say("You can't install this one", p.problem, "bad")
            careful = p.kind == "script" or p.warning
            self.say("Be careful" if careful else "What will happen", notes[0], "warn" if careful else "")
            self.offer("Run in terminal" if p.kind == "script" else "Update" if p.status == "update" else "Install")
        else:
            text = "They get installed one after another."
            if any(p.kind in ("deb", "rpm") for p in self.pkgs):
                text += " You'll be asked for your password once."
            for p in self.pkgs:
                if p.problem:
                    text += f"\n\n{p.name} will be skipped. {p.problem}"
                elif p.warning:
                    text += f"\n\n{p.name}: {p.warning}"
            self.pkgs = [p for p in self.pkgs if not p.problem]
            self.say("What will happen", text, "" if self.pkgs else "bad")
            self.offer(f"Install {len(self.pkgs)}" if self.pkgs else "")
        debs = [p.path for p in self.pkgs if p.kind == "deb"]
        cmds = [engine.apt_cmd(debs)] if debs else []
        for p in self.pkgs:
            cmds += [] if p.kind == "deb" else engine.commands(p)
        self.log.get_buffer().set_text("\n".join(map(engine.shown, cmds)))
        self.commands.set_visible(bool(cmds))

    def main_clicked(self):
        if self.desktop:
            return self.win.launch(self.desktop)
        if self.pkgs[0].kind == "script":
            engine.run_script(self.pkgs[0])
            return self.say("Running in a terminal", "Follow the steps in the terminal window that just opened.")
        fix, pkgs = self.fix, self.pkgs

        def work(job):
            if fix:
                engine.install_fix(fix, job)
            return engine.install(pkgs, job)
        self.start(f"Installing {pkgs[0].name if len(pkgs) == 1 else self.get_title()}", work, self.installed,
                   can_stop=not fix and all(p.kind == "source" for p in pkgs))

    def installed(self, results):
        if isinstance(results, engine.Failure):       # the missing part itself failed to install
            results = [(p, results) for p in self.pkgs]
        good = [p for p, err in results if not err]
        bad = [(p, err) for p, err in results if err]
        if not bad:
            rec = engine.installed().get(good[0].id, {}) if len(good) == 1 else {}
            self.desktop = rec.get("desktop", "")
            if len(good) > 1:
                text = f"{len(good)} apps are installed. Find them in your app menu."
            elif self.desktop:
                text = f"{good[0].name} is in your app menu."
            elif rec.get("commands"):
                text = f"This is a terminal tool. Open a new terminal and type: {rec['commands'][0]}"
            elif rec.get("paths"):
                text = f"It's in {rec['paths'][0]}. A command with the same name already exists, so yours was kept."
            else:
                text = f"{good[0].name} is installed."
            self.say("All done", text, "good")
            self.offer("Open" if self.desktop else "")
        else:
            text = "\n\n".join((f"{p.name}: " if len(results) > 1 else "") + str(err) for p, err in bad)
            if good:
                text = f"Installed: {', '.join(p.name for p in good)}.\n\n{text}"
            self.pkgs = [p for p, _ in bad]
            self.fix = next((err.fix for _, err in bad if err.fix), None)
            self.say("Not installed" if not good else "Some apps didn't install", text, "bad")
            self.offer(f"Install {self.fix} and try again" if self.fix else "Try again")
        self.draw()


class AppPage(TaskPage):
    """An app that's already on the computer: Open or Remove."""

    def __init__(self, win, key, rec):
        facts = [("Version", engine.short(rec["version"]))] if rec["version"] else []
        kind = {"source": "Built from source", "tar": "Unpacked app", "rpm": ".rpm app"}.get(rec["kind"], engine.LABELS[rec["kind"]])
        super().__init__(win, rec["name"], [*facts, ("Type", kind)])
        self.key, self.rec = key, rec
        self.draw_hero([picture(rec["kind"], rec["icon"], 96, rec["desktop"])], rec["name"], rec.get("summary", ""))
        self.show_ready()

    def show_ready(self):
        rec, can = self.rec, engine.removable(self.rec)
        text = ("It's on your computer, ready to use." if rec["desktop"] else
                f"This is a terminal tool. Open a terminal and type: {rec['commands'][0]}" if rec.get("commands") else
                "It's on your computer.")
        if not can:
            text += " It was added another way, so Doorstep can't remove it."
        self.say("Installed", text, "good")
        self.offer("Open" if rec["desktop"] else "", "Remove" if can else "", danger=True)

    def main_clicked(self):
        self.win.launch(self.rec["desktop"])

    def other_clicked(self):
        self.other.set_sensitive(False)
        self.other.set_label("Checking…")
        later(lambda: engine.also_removed(self.rec), self.ask)

    def ask(self, others):
        self.other.set_sensitive(True)
        self.other.set_label("Remove")
        if isinstance(others, engine.Failure):
            return self.say("This one has to stay", str(others), "warn")
        body = "It will be gone from your app menu. Your own files stay."
        if package := self.rec.get("package") or self.rec.get("flatpak"):
            body += f"\n\nPackage: {package}"
        if others:
            body += f"\n\nThese need it, so they go too: {', '.join(others)}"
        dialog = Adw.AlertDialog(heading=f"Remove {self.rec['name']}?", body=body, default_response="no")
        dialog.add_response("no", "Keep")
        dialog.add_response("yes", "Remove")
        dialog.set_response_appearance("yes", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", lambda d, response: response == "yes" and self.start(
            f"Removing {self.rec['name']}", lambda job: engine.remove(self.key, self.rec, job), self.removed))
        dialog.present(self.win)

    def removed(self, result):
        if isinstance(result, engine.Failure):
            self.show_ready()
            return self.say("Not removed", str(result), "bad")
        self.say("All done", f"{self.rec['name']} is gone from your computer.", "good")
        self.offer()


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Doorstep", default_width=900, default_height=700,
                         width_request=520, height_request=420)
        self.app, self.folder, self.cards, self.have, self.round = app, DOWNLOADS, {}, {}, 0
        self.nav = Adw.NavigationView()
        self.toasts = Adw.ToastOverlay(child=self.nav)
        self.set_content(self.toasts)

        add, menu = Gio.Menu(), Gio.Menu()
        add.append("Choose a file…", "win.open")
        add.append("Paste a web link…", "win.link")
        menu.append("Look in another folder…", "win.folder")
        menu.append("Watch Downloads for new apps", "app.watch")
        self.stack = Adw.ViewStack()
        header = Adw.HeaderBar(title_widget=Adw.InlineViewSwitcher(
            stack=self.stack, display_mode=Adw.InlineViewSwitcherDisplayMode.LABELS, css_classes=["round"]))
        header.pack_start(Gtk.MenuButton(label="Add app", menu_model=add, always_show_arrow=False))
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True, tooltip_text="Menu"))
        for name, act in (("folder", self.choose_folder), ("open", self.choose_files), ("link", self.ask_link)):
            action = Gio.SimpleAction(name=name)
            action.connect("activate", lambda *_, act=act: act())
            self.add_action(action)

        self.looking = Adw.Spinner(width_request=18, height_request=18)
        self.place = label("", "title-3", xalign=0)
        self.flow = grid(lambda card: self.show_packages([card.pkg]))
        self.empty = label("", "empty", wrap=True, xalign=0)
        self.finding = Adw.Spinner(width_request=18, height_request=18)
        self.mine = grid(lambda card: self.nav.push(AppPage(self, card.key, card.rec)))
        for name, title, heading, *rest in (("downloads", "Downloads", row(self.place, self.looking), self.flow, self.empty),
                                            ("installed", "Installed", row(label("Your apps", "title-3"), self.finding), self.mine)):
            body = column(heading, *rest, spacing=12, margin_top=14, margin_bottom=28, margin_start=24, margin_end=24)
            self.stack.add_titled(Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER), name, title)
        self.stack.connect("notify::visible-child", lambda *_: self.show_bottom())

        # One bar at the bottom: what's running right now, or what's ticked.
        self.running, self.running_bar = label("", "heading", xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END), Gtk.ProgressBar()
        show = Gtk.Button(label="Show")
        show.connect("clicked", lambda b: self.app.task and self.nav.push(self.app.task))
        self.picked = label("", "dim-label", hexpand=True, xalign=0)
        both = Gtk.Button(label="Install", css_classes=["suggested-action"])
        both.connect("clicked", lambda b: self.show_packages([c.pkg for c in self.ticked()]))
        self.bottom = Gtk.Stack(vhomogeneous=False)
        self.bottom.add_named(column(self.running_bar, row(Adw.Spinner(width_request=20, height_request=20), self.running, show,
                                                           css_classes=["bottom"]), spacing=0), "running")
        self.bottom.add_named(row(self.picked, both, css_classes=["bottom"]), "picked")
        self.home = Adw.ToolbarView(content=self.stack, reveal_bottom_bars=False)
        self.home.add_top_bar(header)
        self.home.add_bottom_bar(self.bottom)
        self.nav.add(Adw.NavigationPage(title="Doorstep", child=self.home))

        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", lambda t, files, x, y: self.open_paths([f.get_path() for f in files.get_files()]) or True)
        self.add_controller(drop)
        GLib.timeout_add(150, self.show_running)
        self.refresh()

    # ----- the page

    def refresh(self):
        """Look at the folder and at the installed apps again."""
        self.round += 1
        this = self.round                             # answers from an older look are ignored
        self.place.set_label("New on your doorstep" if self.folder == DOWNLOADS else f"In {self.folder.name or self.folder}")
        try:
            found = [p for p in self.folder.iterdir() if engine.kind_of(p) and p.is_file()]
            found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            found = []
        ticked = {c.pkg.path for c in self.ticked()}
        left = set(found)

        def looked(path, pkg):
            if this != self.round:
                return
            left.discard(path)
            # Already installed, or not an app at all (photos, backups): nothing to do with it here.
            if not isinstance(pkg, engine.Failure) and pkg.kind != "archive" and pkg.status != "installed":
                results[path] = pkg
            if not left:
                self.fill_new([results[p] for p in found if p in results], ticked)
        results = {}
        self.looking.set_visible(bool(found))
        self.empty.set_visible(not found and not self.cards)
        for path in found:
            later(lambda path=path: engine.inspect(path), lambda pkg, path=path: looked(path, pkg))
        if not found:
            self.fill_new([], ticked)
        self.finding.set_visible(True)
        later(engine.apps, lambda recs: this == self.round and self.fill_mine(recs), pool=None)

    def fill_new(self, pkgs, ticked):
        self.looking.set_visible(False)
        self.flow.remove_all()
        self.cards = {}
        can_tick = [p for p in pkgs if not p.problem and p.kind != "script"]
        for pkg in pkgs:
            ends = []
            tick = Gtk.CheckButton(tooltip_text="Pick this one", active=pkg.path in ticked, css_classes=["selection-mode"])
            if pkg.problem or pkg.status == "update":
                ends.append(label("Can't install" if pkg.problem else "Update", "pill-tag", "blocked" if pkg.problem else "update"))
            if pkg in can_tick and len(can_tick) > 1:
                ends.append(tick)
                tick.connect("toggled", lambda b: self.show_bottom())
            card = Card(picture(pkg.kind, pkg.icon, 48), pkg.name,
                        " · ".join(filter(None, [engine.short(pkg.version), engine.LABELS[pkg.kind]])), *ends)
            card.pkg, card.tick = pkg, tick
            card.set_tooltip_text(pkg.path.name)
            self.cards[pkg.path] = card
            self.flow.append(card)
        self.empty.set_label("Nothing new. Download an app and it shows up here, or drop a file anywhere in this window.")
        self.empty.set_visible(not pkgs)
        self.flow.set_visible(bool(pkgs))
        self.show_bottom()

    def fill_mine(self, recs):
        self.finding.set_visible(False)
        if isinstance(recs, engine.Failure):
            return self.toast(str(recs))
        self.have = recs
        self.mine.remove_all()
        for key, rec in sorted(recs.items(), key=lambda kv: kv[1]["name"].lower()):
            card = Card(picture(rec["kind"], rec["icon"], 48, rec["desktop"]), rec["name"],
                        engine.short(rec["version"]) or rec.get("summary") or "On your computer")
            card.key, card.rec = key, rec
            self.mine.append(card)

    def ticked(self):
        return [c for c in self.cards.values() if c.tick.get_active()]

    def show_bottom(self):
        n = len(self.ticked()) if self.stack.get_visible_child_name() == "downloads" else 0
        self.picked.set_label(f"{n} picked")
        self.bottom.set_visible_child_name("running" if self.app.task else "picked")
        self.home.set_reveal_bottom_bars(bool(self.app.task or n))

    def show_running(self):
        """Keeps the bottom bar in step with the job, so leaving its page never hides it."""
        if task := self.app.task:
            part = task.part
            self.running.set_label(task.doing + (f"… {part:.0%}" if part is not None else "…"))
            self.running_bar.pulse() if part is None else self.running_bar.set_fraction(min(part, 1))
        return True

    def task_ended(self):
        self.refresh()
        if not self.get_visible():
            self.destroy()                            # it was closed while working
            self.app.win = None

    # ----- opening things

    def show_packages(self, pkgs):
        """The page for these files. One that's already installed goes to its own page instead."""
        if not pkgs:
            return
        if len(pkgs) > 1 or pkgs[0].status != "installed":
            return self.nav.push(InstallPage(self, pkgs))
        pkg = pkgs[0]

        def found(rec):
            if isinstance(rec, engine.Failure):
                return self.toast(str(rec))
            self.nav.push(AppPage(self, pkg.id, rec))
        later(lambda: engine.app_for(pkg), found, pool=None)

    def open_paths(self, paths):
        """From Open With, the file chooser, a drop, or a notification."""
        paths = [Path(p) for p in paths if p]
        wait = Adw.Toast(title="Having a look…", timeout=0)
        self.toasts.add_toast(wait)

        def look():
            found, failed = [], None
            for p in paths:
                try:
                    found.append(engine.inspect(p))
                except engine.Failure as e:
                    failed = e
            if not found and failed:
                raise failed
            # scripts need a person at the terminal, so they never join a group
            return found if len(found) == 1 else [p for p in found if p.kind != "script"]

        def done(result):
            wait.dismiss()
            self.toast(str(result)) if isinstance(result, engine.Failure) else self.show_packages(result)
        later(look, done, pool=None)

    def choose_files(self):
        kinds = Gtk.FileFilter(name="Linux apps")
        for end in ("deb", "rpm", "appimage", "flatpakref", "flatpak", "run", "sh", "tar", "gz", "xz", "bz2", "zst",
                    "tgz", "txz", "tbz2", "tbz", "tzst"):
            kinds.add_suffix(end)
        dialog = Gtk.FileDialog(title="Choose a file", default_filter=kinds,
                                initial_folder=Gio.File.new_for_path(str(self.folder)))

        def chosen(d, result):
            try:
                files = d.open_multiple_finish(result)
            except GLib.Error:
                return                                # closed without choosing
            self.open_paths([f.get_path() for f in files])
        dialog.open_multiple(self, None, chosen)

    def choose_folder(self):
        def chosen(d, result):
            try:
                self.folder = Path(d.select_folder_finish(result).get_path())
            except GLib.Error:
                return
            self.refresh()
        Gtk.FileDialog(title="Look in this folder").select_folder(self, None, chosen)

    def launch(self, desktop):
        info = GioUnix.DesktopAppInfo.new_from_filename(desktop) if desktop and Path(desktop).exists() else None
        if not info:
            return self.toast("That app isn't there any more.")
        try:
            info.launch([], self.get_display().get_app_launch_context())
            self.toast(f"Opening {info.get_name()}…")
        except GLib.Error:
            self.toast("That app couldn't be started.")

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=4))

    # ----- web link

    def ask_link(self):
        entry = Gtk.Entry(placeholder_text="https://…", input_purpose=Gtk.InputPurpose.URL, activates_default=True)
        dialog = Adw.AlertDialog(heading="Paste a web link", extra_child=entry, default_response="get",
                                 body="Use the address of the download itself. It's saved in Downloads, and nothing installs until you say so.")
        dialog.add_response("no", "Cancel")
        dialog.add_response("get", "Download")
        dialog.set_response_appearance("get", Adw.ResponseAppearance.SUGGESTED)
        dialog.connect("response", lambda d, r: self.download(entry.get_text().strip()) if r == "get" else None)
        dialog.present(self)
        entry.grab_focus()

    def download(self, url):
        bar = Gtk.ProgressBar(margin_start=60, margin_end=60)
        stop = Gtk.Button(label="Stop", halign=Gtk.Align.CENTER, css_classes=["pill"])
        status = Adw.StatusPage(paintable=Adw.SpinnerPaintable(), title="Downloading", child=column(bar, stop, spacing=24))
        status.get_paintable().set_widget(status)
        view = Adw.ToolbarView(content=status)
        view.add_top_bar(Adw.HeaderBar())
        page = Adw.NavigationPage(title="Downloading", child=view)
        job = engine.Job(print, lambda s: GLib.idle_add(lambda: status.set_description(GLib.markup_escape_text(s)) and False))
        stop.connect("clicked", lambda b: job.stop())
        page.connect("hidden", lambda p: job.stop())  # going back also stops it
        self.nav.push(page)

        def fraction(f):
            GLib.idle_add(lambda: (bar.pulse() if f is None else bar.set_fraction(f)) and False)

        def done(result):
            here = self.nav.get_visible_page() is page
            if here:
                self.nav.pop()
            if isinstance(result, engine.Failure):
                self.toast(str(result))
            elif here:
                self.open_paths([result])
        later(lambda: engine.download(url, DOWNLOADS, job, fraction), done, pool=None)


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.task, self.awake, self.win, self.seen = None, 0, None, set()

    def do_startup(self):
        Adw.Application.do_startup(self)
        css = Gtk.CssProvider()
        css.load_from_path(str(HERE / "style.css"))
        display = Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        Gtk.IconTheme.get_for_display(display).add_search_path(str(HERE / "icons"))
        Gtk.Window.set_default_icon_name(APP_ID)

        watching = AUTOSTART.exists()
        if watching:
            self.hold()                               # keep running without a window
        watch = Gio.SimpleAction.new_stateful("watch", None, GLib.Variant.new_boolean(watching))
        watch.connect("change-state", self.set_watch)
        self.add_action(watch)
        show = Gio.SimpleAction.new("show", GLib.VariantType.new("s"))
        show.connect("activate", lambda a, path: self.open([path.get_string()] if path.get_string() else []))
        self.add_action(show)
        self.set_accels_for_action("win.open", ["<Control>o"])
        self.set_accels_for_action("win.link", ["<Control>l"])
        self.set_accels_for_action("window.close", ["<Control>w", "<Control>q"])

        self.monitor = Gio.File.new_for_path(str(DOWNLOADS)).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
        self.monitor.connect("changed", self.on_download)

    def do_command_line(self, line):
        args = line.get_arguments()[1:]
        if "--quit" in args:
            if self.task:
                line.printerr_literal("Doorstep is busy installing or removing something. Try again when it's done.\n")
                return 1
            self.quit()
        elif "--background" not in args:
            self.open([line.create_file_for_arg(a).get_path() for a in args])
        return 0

    def open(self, paths):
        if not self.win:
            self.win = Window(self)
            self.win.connect("close-request", self.closed)
        self.win.present()
        if paths:
            self.win.open_paths(paths)

    def closed(self, win):
        if self.task:                                 # keep working out of sight; a notification says when it's done
            win.set_visible(False)
            return True
        self.win = None
        return False

    def set_task(self, page):
        """The one job running now, or None. It keeps the app alive and stops the computer from sleeping half way."""
        self.task = page
        if page:
            self.hold()
            self.awake = self.inhibit(self.win, Gtk.ApplicationInhibitFlags.LOGOUT | Gtk.ApplicationInhibitFlags.SUSPEND, page.doing)
        else:
            if self.awake:
                self.uninhibit(self.awake)
            self.release()
        self.win.show_bottom()

    def set_watch(self, action, value):
        if value.get_boolean() == action.get_state().get_boolean():
            return
        if value.get_boolean():
            AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
            AUTOSTART.write_text(f"[Desktop Entry]\nType=Application\nName=Doorstep (watches Downloads)\n"
                                 f"Exec=/usr/bin/python3 {engine._quote(HERE / 'main.py')} --background\n"
                                 f"Icon={APP_ID}\nNoDisplay=true\n")
            self.hold()
        else:
            AUTOSTART.unlink(missing_ok=True)
            self.release()
        action.set_state(value)

    def on_download(self, _monitor, file, other, event):
        """A finished download is either closed after writing, or renamed from its .part name."""
        E = Gio.FileMonitorEvent
        if event in (E.DELETED, E.MOVED_OUT) and self.win and engine.kind_of(Path(file.get_path())):
            return self.win.refresh()
        if event not in (E.CHANGES_DONE_HINT, E.MOVED_IN, E.RENAMED):
            return
        path = Path((other if event == E.RENAMED else file).get_path())
        try:
            stat = path.stat()
        except OSError:
            return
        key = (path, stat.st_size, stat.st_mtime_ns)
        if not engine.kind_of(path) or not stat.st_size or key in self.seen:
            return
        self.seen.add(key)
        if self.win:
            self.win.refresh()
        if self.get_action_state("watch").get_boolean() and not (self.win and self.win.is_active()):
            later(lambda: engine.inspect(path), self.offer)

    def offer(self, pkg):
        if not isinstance(pkg, engine.Failure) and not pkg.problem and pkg.status != "installed":
            self.notify_user(f"new-{pkg.path.name}", f"Install {pkg.name}?",
                             f"{engine.LABELS[pkg.kind]}, just downloaded", str(pkg.path))

    def notify_user(self, key, title, body, path=""):
        note = Gio.Notification.new(title)
        note.set_body(body)
        target = GLib.Variant("s", path)
        note.set_default_action_and_target("app.show", target)
        if path:
            note.add_button_with_target("Take a look", "app.show", target)
        self.send_notification(key, note)


if __name__ == "__main__":
    GLib.set_prgname(APP_ID)
    GLib.set_application_name("Doorstep")
    sys.exit(App().run(sys.argv))
