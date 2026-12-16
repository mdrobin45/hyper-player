import os
import random
import sqlite3
import tempfile
import unittest

from mediaplayer import files, library
from mediaplayer.equalizer import PRESETS, filter_for
from mediaplayer.playlist import Playlist
from mediaplayer.store import Store


def playlist(names="abc", current=0):
    result = Playlist(rng=random.Random(1))
    result.add(list(names))
    if current is not None:
        result.select(current)
    return result


class PlaylistTests(unittest.TestCase):
    def test_plays_in_order_then_stops(self):
        queue = playlist(current=None)
        self.assertEqual([queue.next() for _ in range(4)], ["a", "b", "c", None])
        self.assertEqual(queue.current, "c")

    def test_repeat_all_wraps_both_ways(self):
        queue = playlist(current=2)
        queue.repeat = "all"
        self.assertEqual(queue.next(), "a")
        self.assertEqual(queue.previous(), "c")

    def test_repeat_one_only_applies_when_track_ends_itself(self):
        queue = playlist()
        queue.repeat = "one"
        self.assertEqual(queue.next(automatic=True), "a")
        self.assertEqual(queue.next(), "b")

    def test_shuffle_plays_everything_once(self):
        queue = playlist("abcdefgh", current=3)
        queue.shuffle = True
        played = [queue.current]
        while (item := queue.next()) is not None:
            played.append(item)
        self.assertEqual(played[0], "d")
        self.assertEqual(sorted(played), list("abcdefgh"))

    def test_turning_shuffle_off_keeps_current_and_restores_order(self):
        queue = playlist("abcd", current=1)
        queue.shuffle = True
        queue.shuffle = False
        self.assertEqual(queue.current, "b")
        self.assertEqual(queue.next(), "c")

    def test_remove_before_current_keeps_current(self):
        queue = playlist(current=2)
        self.assertFalse(queue.remove(0))
        self.assertEqual(queue.current, "c")

    def test_remove_current_continues_with_following_item(self):
        for position, following in ((0, "b"), (1, "c"), (2, None)):
            with self.subTest(position=position):
                queue = playlist(current=position)
                self.assertTrue(queue.remove(position))
                self.assertEqual(queue.next(), following)

    def test_remove_current_while_shuffled_skips_nothing(self):
        queue = playlist("abcdef", current=2)
        queue.shuffle = True
        queue.next()
        removed = queue.current
        queue.remove(queue.index)
        rest = []
        while (item := queue.next()) is not None:
            rest.append(item)
        self.assertEqual(sorted(rest), sorted(set("abcdef") - {"c", removed}))

    def test_has_next_agrees_with_next(self):
        for repeat in ("off", "all", "one"):
            for current in (None, 0, 2):
                with self.subTest(repeat=repeat, current=current):
                    queue = playlist(current=current)
                    queue.repeat = repeat
                    self.assertEqual(queue.has_next, queue.next() is not None)

    def test_empty(self):
        queue = Playlist()
        self.assertFalse(queue.has_next)
        self.assertIsNone(queue.next())
        self.assertIsNone(queue.previous())
        self.assertIsNone(queue.current)


class FilesTests(unittest.TestCase):
    def test_folder_is_filtered_and_sorted_naturally(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("10.mp3", "2.mp3", "notes.txt", ".hidden.mp3", "x.MKV"):
                open(os.path.join(folder, name), "w").close()
            names = [os.path.basename(p) for p in files.expand([folder])]
        self.assertEqual(names, ["2.mp3", "10.mp3", "x.MKV"])

    def test_code_files_are_not_taken_for_recordings(self):
        with tempfile.TemporaryDirectory() as folder:
            contents = {
                "code.ts": b"import { Config } from './config';\n" * 100,
                "types.d.mts": b"G" + b"export {};\n" * 200,
                "empty.ts": b"",
                "tv.ts": (b"\x47" + bytes(187)) * 8,
                "cut-off.ts": bytes(50) + (b"\x47" + bytes(187)) * 8,
                "camera.mts": (bytes(4) + b"\x47" + bytes(187)) * 8,
                "node_modules/package/sound.mp3": b"x",
            }
            for name, content in contents.items():
                path = os.path.join(folder, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as file:
                    file.write(content)
            names = [os.path.basename(p) for p in files.expand([folder])]
        self.assertEqual(sorted(names), ["camera.mts", "cut-off.ts", "tv.ts"])

    def test_chosen_file_is_kept_whatever_its_extension(self):
        self.assertEqual(files.expand(["/x/odd.bin"]), ["/x/odd.bin"])

    def test_format_time(self):
        self.assertEqual(files.format_time(None), "0:00")
        self.assertEqual(files.format_time(65.9), "1:05")
        self.assertEqual(files.format_time(3725), "1:02:05")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def test_resume_position(self):
        self.store.save_position("/a", 120, 600)
        self.assertEqual(self.store.position("/a"), 120)

    def test_finished_or_barely_started_is_forgotten(self):
        for position in (5, 590):
            self.store.save_position("/a", 120, 600)
            self.store.save_position("/a", position, 600)
            self.assertEqual(self.store.position("/a"), 0)

    def test_settings_keep_their_type(self):
        self.assertEqual(self.store.get("volume", 80.0), 80.0)
        self.store.set("volume", 55.5)
        self.assertEqual(self.store.get("volume", 80.0), 55.5)


class StreamTests(unittest.TestCase):
    def test_streams_are_told_from_files(self):
        self.assertTrue(files.is_stream("https://example.com/live"))
        for path in ("/home/a/b.mp3", "http://", "file:///a.mp3", "https", "a:b"):
            self.assertFalse(files.is_stream(path), path)

    def test_names_and_types_ignore_the_query(self):
        address = "https://example.com/My%20Song.mp3?token=a.mkv"
        self.assertEqual(files.display_name(address), "My Song.mp3")
        self.assertTrue(files.is_audio(address))
        self.assertEqual(files.display_name("http://radio.example:8000/"), "radio.example")


class EqualizerTests(unittest.TestCase):
    def test_flat_needs_no_filter(self):
        self.assertEqual(filter_for(PRESETS["Flat"]), "")

    def test_boost_is_balanced_by_turning_down(self):
        self.assertTrue(filter_for(PRESETS["Bass Boost"]).startswith("lavfi=[volume=-6dB,"))
        self.assertIn("volume=0dB", filter_for([-3] * 10).replace("-0dB", "0dB"))


def song(path, **tags):
    return library.Media(path, 0, 0, "song", tags.pop("title", path), **tags)


class LibraryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = os.path.join(folder.name, "media")
        os.mkdir(self.root)
        self.library = library.Library(os.path.join(folder.name, "data", "library.db"))
        self.addCleanup(self.library.close)

    def touch(self, name, content="x"):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as file:
            file.write(content)
        return path

    def test_scan_adds_updates_and_removes(self):
        first = self.touch("b.mp3")
        self.touch("sub/a.mkv")
        self.assertTrue(self.library.scan([self.root]))
        self.assertEqual([m.title for m in self.library.songs()], ["b"])
        self.assertEqual([m.title for m in self.library.videos()], ["a"])
        self.assertFalse(self.library.scan([self.root]))
        self.touch("b.mp3", "changed")
        self.assertTrue(self.library.scan([self.root]))
        os.remove(first)
        self.assertTrue(self.library.scan([self.root]))
        self.assertEqual(self.library.songs(), [])

    def test_unplugged_drive_keeps_its_entries_but_removed_folder_does_not(self):
        self.touch("drive/a.mp3")
        drive = os.path.join(self.root, "drive")
        self.library.scan([drive])
        os.rename(drive, drive + "-away")
        self.library.scan([drive])
        self.assertEqual(len(self.library.songs()), 1)
        self.library.scan([])
        self.assertEqual(len(self.library.songs()), 0)

    def test_nested_folders_are_scanned_once(self):
        inner = os.path.join(self.root, "inner")
        os.mkdir(inner)
        root = os.path.realpath(self.root)
        self.assertEqual(library.without_nested([inner, self.root, self.root]), [root])

    def test_albums(self):
        found = library.albums(
            [
                song("/x/2.mp3", album="Hits", artist="A", track=2),
                song("/x/1.mp3", album="Hits", artist="B", track=1),
                song("/x/0.mp3", album="Hits", artist="B"),
                song("/y/1.mp3", album="Hits", artist="C"),
                song("/p/1.mp3", album="Two", artist="D", album_artist="D", disc=1),
                song("/q/1.mp3", album="Two", artist="D & E", album_artist="D", disc=2),
                song("/z/no-album.mp3"),
            ]
        )
        self.assertEqual(
            [(a.title, a.artist, [s.path for s in a.songs]) for a in found],
            [
                ("Hits", "Various Artists", ["/x/1.mp3", "/x/2.mp3", "/x/0.mp3"]),
                ("Hits", "C", ["/y/1.mp3"]),
                ("Two", "D", ["/p/1.mp3", "/q/1.mp3"]),
            ],
        )

    def test_search_needs_every_word(self):
        self.assertTrue(library.matches("song EVE", "Evening Song", "Artist"))
        self.assertFalse(library.matches("song morning", "Evening Song"))


class OldStoreTests(unittest.TestCase):
    def test_database_from_version_0_1_is_upgraded(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "player.db")
            old = sqlite3.connect(path)
            with old:
                old.execute(
                    "CREATE TABLE positions (path TEXT PRIMARY KEY,"
                    " position REAL NOT NULL, saved REAL NOT NULL)"
                )
                old.execute("INSERT INTO positions VALUES ('/a', 120, 1)")
            old.close()
            store = Store(path)
            self.assertEqual(store.position("/a"), 120)
            store.save_position("/b", 60, 600)
            self.assertEqual(store.unfinished(5), [("/b", 60, 600)])
            store.close()


class SpectrumTests(unittest.TestCase):
    def test_bars_show_where_the_sound_is(self):
        import math

        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from mediaplayer.spectrum import BARS, RATE, SIZE, bars

        def tone(hertz):
            return [int(9000 * math.sin(2 * math.pi * hertz * i / RATE)) for i in range(SIZE)]

        self.assertEqual(bars([0] * SIZE), [0] * BARS)
        low, high = bars(tone(125)), bars(tone(5000))
        self.assertLess(low.index(max(low)), BARS // 3)
        self.assertGreater(high.index(max(high)), BARS * 2 // 3)


if __name__ == "__main__":
    unittest.main()
