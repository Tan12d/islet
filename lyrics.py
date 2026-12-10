"""Synced lyrics from LRCLIB (lrclib.net, free, no key): fetched on a thread when the song changes."""
import json
import re
import threading
import urllib.parse
import urllib.request

API = "https://lrclib.net/api/"
STAMP = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")


def parse_lrc(text):
    """[(seconds, line)] sorted by time from LRC text; a line with several stamps appears at each."""
    out = []
    for raw in (text or "").splitlines():
        stamps = STAMP.findall(raw)
        words = STAMP.sub("", raw).strip()
        out += [(int(m) * 60 + float(s), words) for m, s in stamps]
    return sorted(out)


def _get(path, **q):
    req = urllib.request.Request(API + path + "?" + urllib.parse.urlencode({k: v for k, v in q.items() if v}),
                                 headers={"User-Agent": "Islet (Windows island app)"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def fetch(title, artist, album="", duration=0):
    """Synced lines for a song, [] when LRCLIB has none."""
    hit = _get("get", track_name=title, artist_name=artist, album_name=album,
               duration=int(duration) if duration else None)
    if not (hit and hit.get("syncedLyrics")):   # exact match missed: take the best search result with timing
        found = _get("search", track_name=title, artist_name=artist) or []
        hit = next((h for h in found if h.get("syncedLyrics")), None)
    return parse_lrc(hit["syncedLyrics"]) if hit else []


class Lyrics:
    def __init__(self, on_ready):
        self.on_ready = on_ready   # called on the worker thread; hop to the UI thread yourself
        self.key, self.lines, self.cache = None, [], {}

    def load(self, title, artist, album="", duration=0):
        key = (title, artist)
        if key == self.key:
            return
        self.key, self.lines = key, self.cache.get(key, [])
        if key in self.cache or not title:
            self.on_ready()
            return

        def work():
            lines = fetch(title, artist, album, duration)
            self.cache[key] = lines
            if self.key == key:
                self.lines = lines
            self.on_ready()
        threading.Thread(target=work, daemon=True).start()

    def index_at(self, pos):
        """Index of the line being sung at pos seconds, -1 before the first."""
        i = -1
        for n, (t, _) in enumerate(self.lines):
            if t > pos:
                break
            i = n
        return i


if __name__ == "__main__":
    lines = parse_lrc("[00:01.50]one\n[00:03.00][00:09.00]two\nno stamp\n[01:02.25]three")
    assert lines == [(1.5, "one"), (3.0, "two"), (9.0, "two"), (62.25, "three")], lines
    ly = Lyrics(lambda: None)
    ly.lines = lines
    assert [ly.index_at(t) for t in (0, 1.5, 5, 70)] == [-1, 0, 1, 3]
    print("lyrics ok")
