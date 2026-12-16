#!/usr/bin/env python3
"""Turns the drawings in this folder into the app's backgrounds. Needs ffmpeg."""

import os
import subprocess

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET = os.path.join(os.path.dirname(HERE), "mediaplayer", "images")

for name in ("library", "music"):
    png = os.path.join(TARGET, f"{name}.png")
    GdkPixbuf.Pixbuf.new_from_file(os.path.join(HERE, f"{name}.svg")).savev(png, "png", [], [])
    # A little noise keeps the dark gradients from showing stripes.
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", png, "-vf", "noise=alls=3:allf=u",
         "-q:v", "3", os.path.join(TARGET, f"{name}.jpg")],
        check=True,
    )  # fmt: skip
    os.remove(png)
