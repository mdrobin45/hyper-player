# Hyper Player

An easy to use video and music player for Ubuntu, built with Python, GTK4,
libadwaita and libmpv.

## Run it

```bash
sudo apt install --no-install-recommends libmpv2 python3-mpv python3-mutagen python3-gi gir1.2-adw-1
```

```bash
./hyper-player
```

You can also give it files or folders: `./hyper-player ~/Music`

## Run the tests

```bash
python3 -m unittest discover -s tests -t .
```

These open the real player and use it, without sound, on an invisible desktop:

```bash
tests/run_window_tests.py
```

Add `--visible` to watch it on your own desktop, or `--snap` to test the
installed Snap. Your own library and settings are not used. This needs
`ffmpeg`, and Hyper Player must be closed for those two.

## Build the Snap

This needs `snapcraft` and LXD (`sudo snap install snapcraft --classic`,
`sudo snap install lxd`, then `lxd init --auto`).

```bash
snapcraft pack
```

```bash
sudo snap install --dangerous ./hyper-player_1.1.0_amd64.snap
```

To play files from USB drives, the Snap needs one extra permission:

```bash
sudo snap connect hyper-player:removable-media
```

## Where things are

| File | What it does |
|---|---|
| `mediaplayer/window.py` | The window, controls, queue and keyboard shortcuts |
| `mediaplayer/library_page.py` | The library screen |
| `mediaplayer/library.py` | Scans folders, reads tags, groups albums and artists |
| `mediaplayer/thumbnails.py` | Video thumbnails, covers and seek bar previews |
| `mediaplayer/style.css` | Colors and looks |
| `mediaplayer/images/` | Backgrounds, made from `art/` by `art/make_images.py` |
| `mediaplayer/spectrum.py` | The bars around the album cover |
| `mediaplayer/equalizer.py` | Equalizer presets and filter |
| `mediaplayer/dialogs.py` | Equalizer, network stream, folder and shortcut windows |
| `mediaplayer/engine.py` | Playback with libmpv, and drawing video inside GTK |
| `mediaplayer/mpris.py` | Media keys and Ubuntu's media controls (MPRIS over D-Bus) |
| `mediaplayer/playlist.py` | Queue order, shuffle and repeat |
| `mediaplayer/store.py` | Remembers positions and settings |
| `mediaplayer/files.py` | Finds media files |
| `data/` | Icon, app menu entry and store description |
| `mediaplayer/libmpv.py` | Finds the video engine, also inside the Snap |
| `snap/snapcraft.yaml` | Snap packaging |

## Before publishing

The Snap name `hyper-player` is registered. The app ID is
`io.github.mdrobin45.HyperPlayer`; do not change it after publishing. It is in
`mediaplayer/__init__.py`, `snap/snapcraft.yaml`, `data/` and its file names,
and they must all match, or the Snap will not open.

- Set `grade: stable` in `snap/snapcraft.yaml`.
- Add a website, screenshots and a developer name to the metainfo file.

## License

GPL-3.0-only. See `LICENSE`.
