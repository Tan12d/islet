"""Voice commands: listen once with Windows' built-in offline speech recognizer and turn the phrase into a command.

Only a fixed list of phrases is recognized (a grammar), so it works without internet and won't act on stray talk.
It uses the desktop engine (System.Speech) through a hidden PowerShell: the newer WinRT recognizer never
returns from a plain desktop process.
"""
import os
import subprocess
import threading

NO_WINDOW = 0x08000000
PS = r"""
Add-Type -AssemblyName System.Speech
$e = New-Object System.Speech.Recognition.SpeechRecognitionEngine
$c = New-Object System.Speech.Recognition.Choices
$c.Add([string[]]($env:ISLET_PHRASES -split '\|'))
$e.LoadGrammar((New-Object System.Speech.Recognition.Grammar((New-Object System.Speech.Recognition.GrammarBuilder($c)))))
$e.SetInputToDefaultAudioDevice()
$e.EndSilenceTimeout = [TimeSpan]::FromSeconds(0.5)
$e.UpdateRecognizerSetting("CFGConfidenceRejectionThreshold", 5)   # default rejects most non-US accents outright
[Console]::Out.WriteLine("ready")
while ($null -ne ($wait = [Console]::In.ReadLine())) {
  $e.SetInputToDefaultAudioDevice()   # follow the default microphone (headset connected since)
  $e.InitialSilenceTimeout = [TimeSpan]::FromSeconds([double]$wait)
  [Console]::Out.WriteLine("listening")
  $r = $e.Recognize([TimeSpan]::FromSeconds([double]$wait + 4))
  $e.SetInputToNull()   # let go of the microphone between commands
  if ($r) { [Console]::Out.WriteLine($r.Text + "`t" + $r.Confidence) } else { [Console]::Out.WriteLine("") }
}
"""
MIN_CONFIDENCE = 0.45   # below this it was probably something else
LOG = None              # a file path: every attempt is noted there (what was heard, how sure), for "it didn't catch it"

BASE = {
    "play": ("media", "toggle"), "pause": ("media", "toggle"), "play music": ("media", "toggle"),
    "pause music": ("media", "toggle"), "resume music": ("media", "toggle"),
    "next": ("media", "next"), "next song": ("media", "next"), "skip": ("media", "next"), "skip song": ("media", "next"),
    "previous": ("media", "prev"), "previous song": ("media", "prev"), "go back": ("media", "prev"),
    "volume up": ("volume", "up"), "louder": ("volume", "up"), "volume down": ("volume", "down"),
    "quieter": ("volume", "down"), "mute": ("volume", "mute"), "unmute": ("volume", "unmute"),
    "mute microphone": ("hotkey", "mic"), "unmute microphone": ("hotkey", "mic"),
    "start timer": ("hotkey", "timer"), "pause timer": ("hotkey", "timer"), "resume timer": ("hotkey", "timer"),
    "open island": ("island", "open"), "close island": ("island", "close"),
    "hide islet": ("hotkey", "hide"),
    "copy text from screen": ("hotkey", "ocr"), "read screen": ("hotkey", "ocr"),
    "show camera": ("hotkey", "camera"), "hide camera": ("hotkey", "camera"),
    "start recording": ("hotkey", "obs_rec"), "stop recording": ("hotkey", "obs_rec"),
    "what time is it": ("say", "time"),
}


def phrases(pages):
    """Every phrase -> (op, arg). pages: [(key, label)] of the island's pages, each opened with 'open <label>'."""
    table = dict(BASE)
    for key, label in pages:
        for word in ("open", "show"):
            table.setdefault(f"{word} {label.lower()}", ("page", key))
    return table


def match(text, table):
    """The command for what was heard, or None. Lower case and surrounding punctuation don't matter."""
    return table.get((text or "").lower().strip(" .!?,"))


def _log(msg):
    if not LOG:
        return
    import time
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


class Listener:
    """One speech engine kept loaded in a hidden PowerShell, so a command is heard the moment you ask."""

    def __init__(self):
        self.proc, self.table, self.lock = None, None, threading.Lock()

    def _start(self, table):
        self.stop()
        env = dict(os.environ, ISLET_PHRASES="|".join(table))
        self.proc = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS], env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, encoding="utf-8", creationflags=NO_WINDOW)
        self.table = dict(table)
        if self.proc.stdout.readline().strip() != "ready":
            err = (self.proc.stderr.read().strip().splitlines() or ["speech recognizer failed to start"])[0]
            self.stop()
            raise OSError(err)

    def warm(self, table):
        """Load the engine ahead of time (on a thread) so the first command isn't slow."""
        threading.Thread(target=lambda: self.listen(table, None, 0), daemon=True).start()

    def listen(self, table, done, seconds=5.0, ready=None):
        """Listen once; done(text, error) runs on a worker thread. text is '' when nothing in the list was heard
        clearly. ready() runs (same thread) the moment the microphone is live. seconds=0 only loads the engine."""
        def work():
            with self.lock:
                try:
                    if self.proc is None or self.proc.poll() is not None or self.table != table:
                        self._start(table)
                    if not seconds:
                        return
                    self.proc.stdin.write(f"{seconds}\n")
                    self.proc.stdin.flush()
                    if self.proc.stdout.readline().strip() != "listening":
                        raise OSError("speech recognizer stopped")
                    if ready:
                        ready()
                    line = self.proc.stdout.readline()
                    if not line:
                        raise OSError("speech recognizer stopped")
                except (OSError, ValueError) as exc:
                    self.stop()
                    _log(f"error: {exc}")
                    if done:
                        done("", str(exc) or type(exc).__name__)
                    return
            text, _, conf = line.rstrip("\n").partition("\t")
            try:
                sure = float(conf) >= MIN_CONFIDENCE
            except ValueError:
                sure = False
            _log(f"heard {text!r} confidence {conf or '-'}: " + ("accepted" if sure else "nothing usable") if text
                 else "heard nothing (silence, or the microphone is muted / too quiet)")
            done(text.strip() if sure else "", None)
        threading.Thread(target=work, daemon=True).start()

    def stop(self):
        if self.proc:
            try:
                self.proc.kill()
            except OSError:
                pass
            self.proc = None


if __name__ == "__main__":
    t = phrases([("dev", "Developer"), ("weather", "Weather"), ("screentime", "Screen Time")])
    assert match("Next song.", t) == ("media", "next")
    assert match("open developer", t) == ("page", "dev") and match("Show Screen Time", t) == ("page", "screentime")
    assert match("order pizza", t) is None and match("", t) is None
    assert all(p == p.lower() for p in t)
    # the recognizer must start, open the microphone and give up on silence without an error
    import time
    ev, out = threading.Event(), []
    lis = Listener()
    for n in range(2):   # the second listen reuses the loaded engine, so it starts at once
        ev.clear(); out.clear()
        t0 = time.time()
        lis.listen(phrases([]), lambda *a: (out.append(a), ev.set()), seconds=1, ready=lambda: out.append("ready"))
        assert ev.wait(40), "recognizer never returned"
        assert out[0] == "ready" and out[1][1] is None, out
        print(f"listen {n + 1}: {time.time() - t0:.1f}s, heard {out[1][0]!r}")
    lis.stop()
    print("voice ok")
