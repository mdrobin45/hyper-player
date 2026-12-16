#!/usr/bin/env python3
"""Tests the player by opening and using it, without sound.

    tests/run_window_tests.py            on an invisible desktop
    tests/run_window_tests.py --visible  on your own desktop
    tests/run_window_tests.py --snap     the installed Snap, on your own desktop

Your own library and settings are not used. Needs ffmpeg to make test media;
the invisible desktop needs gnome-shell and dbus-broker.
"""

import argparse
import functools
import http.server
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECKS = os.path.join(PROJECT, "tests", "window_checks.py")
# The Snap has its own /tmp, so the files must be somewhere in the home folder.
FILES = os.path.join(PROJECT, "window-test-files")
SNAP = "hyper-player"

BUS_CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>session</type><policy context="default">
<allow send_destination="*"/><allow receive_sender="*"/><allow own="*"/></policy></busconfig>
"""

# Started by systemd the bus gets its socket as file 3; this does the same.
START_BUS = """
import os, sys
os.dup2(int(sys.argv[1]), 3)
os.set_inheritable(3, True)
os.environ.update(LISTEN_FDS="1", LISTEN_PID=str(os.getpid()), LISTEN_FDNAMES="dbus.socket")
os.execvp("dbus-broker-launch",
          ["dbus-broker-launch", "--scope", "user", "--config-file", sys.argv[2]])
"""

# Runs inside the Snap's sandbox, with the same setup as the `hyper-player` file.
IN_SNAP = """
for folder in "$SNAP"/gnome-platform/usr/lib/*/blas "$SNAP"/gnome-platform/usr/lib/*/lapack; do
    LD_LIBRARY_PATH="$LD_LIBRARY_PATH:$folder"
done
data="$SNAP_USER_DATA/window-tests"
export LD_LIBRARY_PATH PYTHONDONTWRITEBYTECODE=1
export XDG_DATA_HOME="$data/data" XDG_CACHE_HOME="$data/cache"
rm -rf "$data"
python3 "$1" "$SNAP/app" "$2" "$3" first && python3 "$1" "$SNAP/app" "$2" "$3" second
result=$?
rm -rf "$data"
exit $result
"""


def make_media():
    def ffmpeg(target, *arguments):
        path = os.path.join(FILES, "media", target)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", *arguments, path], check=True)

    def source(text):
        return "-f", "lavfi", "-i", text

    x264 = ("-c:v", "libx264", "-preset", "ultrafast")
    ffmpeg("Videos/Clip.mkv", *source("testsrc2=s=1280x720:d=90"), *source("sine=440:d=90"), *x264)
    ffmpeg("Videos/TV Recording.ts", *source("testsrc2=d=20"), *x264)
    with open(os.path.join(FILES, "media", "Videos", "code.ts"), "w") as file:
        file.write("import x from './y';\n" * 100)
    ffmpeg("Music/cover.jpg", *source("mandelbrot=s=500x500"), "-frames:v", "1")
    for number in (1, 2, 3):
        tags = {"title": f"Blue {number}", "artist": "Band", "album": "Album", "track": number}
        options = [o for key, value in tags.items() for o in ("-metadata", f"{key}={value}")]
        ffmpeg(f"Music/{number}.mp3", *source(f"sine={number * 200}:d=40"), *options)


@contextmanager
def stream():
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *_):
            pass

    folder = os.path.join(FILES, "media", "Music")
    handler = functools.partial(Quiet, directory=folder)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}/1.mp3"
        server.shutdown()


@contextmanager
def invisible_desktop():
    """A GNOME desktop without a screen, on its own bus with its own settings."""
    started = []
    with tempfile.TemporaryDirectory() as folder, socket.socket(socket.AF_UNIX) as listener:
        config = os.path.join(folder, "bus.conf")
        with open(config, "w") as file:
            file.write(BUS_CONFIG)
        address = os.path.join(folder, "bus")
        listener.bind(address)
        listener.listen()
        display = f"hyper-player-test-{os.getpid()}"
        environment = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
        environment.update(DBUS_SESSION_BUS_ADDRESS=f"unix:path={address}", GSETTINGS_BACKEND="memory")
        for kind in ("CONFIG", "DATA", "CACHE", "STATE"):
            environment[f"XDG_{kind}_HOME"] = os.path.join(folder, kind.lower())
        quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "env": environment}
        try:
            number = str(listener.fileno())
            started.append(subprocess.Popen(
                [sys.executable, "-c", START_BUS, number, config],
                pass_fds=[listener.fileno()], **quiet,
            ))  # fmt: skip
            started.append(subprocess.Popen(
                ["gnome-shell", "--headless", "--wayland", "--no-x11",
                 "--virtual-monitor", "1400x950", "--wayland-display", display],
                **quiet,
            ))  # fmt: skip
            screen = os.path.join(os.environ["XDG_RUNTIME_DIR"], display)
            for _ in range(60):
                if os.path.exists(screen):
                    break
                time.sleep(0.5)
            else:
                sys.exit("The invisible desktop did not start. Try --visible.")
            time.sleep(4)  # until its start animation is over
            yield {**environment, "WAYLAND_DISPLAY": display}
        finally:
            for process in reversed(started):
                process.terminate()
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:
                    process.kill()


def test_project(environment, address):
    environment = {
        **environment,
        "PYTHONDONTWRITEBYTECODE": "1",
        "XDG_DATA_HOME": os.path.join(FILES, "data"),
        "XDG_CACHE_HOME": os.path.join(FILES, "cache"),
    }
    for start in ("first", "second"):
        command = [sys.executable, CHECKS, PROJECT, os.path.join(FILES, "media"), address, start]
        result = subprocess.run(command, env=environment).returncode
        if result:
            return result
    return 0


def test_snap(address):
    script = os.path.join(FILES, "in-snap.sh")
    with open(script, "w") as file:
        file.write(IN_SNAP)
    command = ["sh", script, CHECKS, os.path.join(FILES, "media"), address]
    return subprocess.run(["snap", "run", "--shell", SNAP, "-c", '"$0" "$@"', *command]).returncode


def main():
    parser = argparse.ArgumentParser(description="Tests the player by opening and using it.")
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--visible", action="store_true", help="use your own desktop")
    where.add_argument("--snap", action="store_true", help="test the installed Snap")
    options = parser.parse_args()
    shutil.rmtree(FILES, ignore_errors=True)
    try:
        make_media()
        with stream() as address:
            if options.snap:
                result = test_snap(address)
            elif options.visible:
                result = test_project(os.environ, address)
            else:
                with invisible_desktop() as environment:
                    result = test_project(environment, address)
    finally:
        shutil.rmtree(FILES, ignore_errors=True)
    print("All window tests passed" if result == 0 else f"Window tests failed ({result})")
    return result


if __name__ == "__main__":
    sys.exit(main())
