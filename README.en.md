# Paimon Launcher

A native Genshin Impact launcher for Linux, built with Python, GTK4 and libadwaita.

[Русский](README.md) · [Downloads](https://github.com/edgarsskills-fix/paimon-launcher/releases)

Installs, updates, preloads and verifies game files through HoYoPlay/Sophon, then
launches the game with Proton and Steam Linux Runtime. GameMode and MangoHud are
optional. The application appears as **Genshin Impact** in the desktop menu.

This is an independent project, not an official HoYoverse product. Game files,
Proton, user accounts and Wine prefixes are not included in the repository.

## Requirements and install

Python >= 3.14 is required for `compression.zstd`, plus PyGObject, NumPy, GTK4 and
libadwaita. The 0.3.x application was tested on CachyOS x86_64 with GTK
4.24.1 and libadwaita 1.10.0. Other distributions and Proton configurations are
not advertised as tested.

On Arch / CachyOS:

```sh
sudo pacman -S --needed python python-gobject python-numpy gtk4 libadwaita
# optional, for the live background:
sudo pacman -S --needed gst-plugin-gtk4 gst-plugins-base gst-plugins-good gst-plugin-va
git clone https://github.com/edgarsskills-fix/paimon-launcher.git
cd paimon-launcher
sha256sum -c SNAPSHOT.sha256
sh setup.sh
```

Alternatively, download and extract the complete release archive and run the last
two commands inside its directory. Run the per-user installer without sudo.
`sh setup.sh --check` performs checks without installing.

Open **Genshin Impact** from the desktop menu and select the game directory and
your installed Proton version in settings. The game downloads from HoYoverse;
Steam Linux Runtime downloads from Valve. An Internet connection is required.

The optional GNOME game-window icon association is documented in the
[Russian guide](README.md); it is not installed automatically because
`steam_app_0` can be shared by unrelated Proton games.

## Preserved application

The uninstall script, launcher template, icon and `hpatch.py` remain
byte-for-byte identical to the working snapshot. Version 0.3.1 changes
`sophon.py` (fixes the preload error `unsupported operand type(s) for &: 'str'
and 'int'`, caused by a nested protobuf message in the patch manifest being
decoded as a UTF-8 string) and the version number in `paimon_launcher.py`.
Version 0.3.2 adds self-update (`selfupdate.py`, also copied by `install.sh`):
on start and every three hours the launcher checks the latest GitHub release and
offers "Обновить лаунчер до …" in its menu. Only the launcher modules are replaced,
after checking them against `SNAPSHOT.sha256` from the release archive; the previous
ones are kept in `~/.local/lib/paimon-launcher/.backup/`. Install 0.3.2 manually
once per machine; later versions arrive through the menu.
Since 0.4.2 every start shows the next background of the current version; this can be
switched off in the settings.

Since 0.4.1 the launcher offers to install the missing GStreamer packages itself (Arch / CachyOS;
the system asks for the password).

Version 0.4.0 brings the look of the official HoYoPlay launcher: the live video background
of the current version with a soft loop, its title and "version overview" button, banners,
news tabs, social links and support. The video is decoded by the GPU and stops while the
game is running or the window is hidden; without a network the cached files are shown, and
without a video or GStreamer plugins the static picture. HoYoverse files are not part of
this repository: they are downloaded at run time into `~/.cache/paimon-launcher/`.

Version 0.3.3 adds a Gamescope switch to the settings (fullscreen at the monitor's
resolution and refresh rate by default, custom arguments supported). Settings live in
`config.json` and survive launcher updates; manual edits to the launcher code do not.
Hashes of all application files are in `SNAPSHOT.sha256`. Documentation, licensing and `setup.sh` were added
separately. `setup.sh` prepares directories, invokes the original installer and
installs license notices. No game patches or account migration are added.

Run `sh uninstall.sh` to remove the application. Game data, settings and prefixes
are retained. The optional icon association must be removed separately if installed.

## License

Original project code: [MIT](LICENSE). The HDiffPatch-based patch reader retains
its [upstream notice](licenses/HDiffPatch-MIT.txt). Game artwork is excluded from
the code license. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md),
[CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).
