# Doorstep

Your download lands on the doorstep, and one click brings it inside: a one-click installer for apps you download on Linux.

![Doorstep's Downloads page with four new apps, ready to install](docs/home.png)

Linux apps come as `.deb`, `.rpm`, AppImage, Flatpak and plain archives, and each one installs differently. Doorstep knows what to do with each kind, shows you what is happening, and can remove the app again later.

<p>
  <img src="docs/progress.png" width="49%" alt="An app being installed, with a progress bar and the time taken">
  <img src="docs/bottom.png" width="49%" alt="The Downloads page with a progress bar along the bottom">
</p>

## Give it an app

- **Double-click** a `.deb`, `.rpm`, AppImage or `.flatpakref` file. For archives and scripts, right-click and choose **Open With**, then **Doorstep**.
- **Drag** a file onto the window.
- **Paste a link** to the download, under **Add app**.
- **Just download it.** Doorstep notices new apps in Downloads and offers to install them. You can turn this off in the menu.

## What it does with each kind of file

| File | What happens | Password |
|---|---|---|
| `.deb` | Installed by your system, with any extra parts it needs | Once |
| `.rpm` | Converted from Fedora's format first. Most work, some don't | Once |
| `.AppImage` | Copied and added to your app menu | No |
| `.flatpakref`, `.flatpak` | Installed by Flatpak, just for you | No |
| `.tar.gz`, `.tar.xz` with an app | Unpacked and added to your app menu, or set up as a terminal command | No |
| `.tar.gz`, `.tar.xz` with source code | Built into an app. If a part is missing, it names it | Only for missing parts |
| `.run`, `.sh` | Opened in a terminal after a warning. Doorstep can't remove these later | Depends |

## Good to know

- **It never replaces your things.** If a file or command with the same name is already there, yours stays.
- **It never sees your password.** Your system's own password window asks for it.
- **It can't tell if an app is safe.** It only makes installing easy, so download from the app's real website.

## Install

Made for Debian 13 with GNOME. It needs Python 3, GTK 4 and libadwaita 1.7 or newer. On this page choose **Code**, then **Download ZIP**, unzip it, and in that folder run:

```bash
./install.sh
```

Then find **Doorstep** in your app menu. This also makes it the app that opens `.deb`, `.rpm`, AppImage and `.flatpakref` files, and starts it quietly with your computer to watch Downloads. `./uninstall.sh` takes it out again; apps you installed with it stay.

## For developers

`src/engine.py` works out what a file is and installs or removes it, `src/main.py` is the window, and `src/style.css` holds the colours. The engine has a self-check that runs in a throwaway home folder:

```bash
python3 tests/test_engine.py
```

Installing and removing with a password, and Flatpak installs, have not had a full real-world test yet.
