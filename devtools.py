"""Developer page data: dev servers listening on this PC, a project's git state, its last CI run, Docker containers."""
import json
import os
import subprocess
import threading
import time

import psutil

NO_WINDOW = 0x08000000
# Windows' own listeners, not dev servers
SYSTEM = {"system", "svchost.exe", "lsass.exe", "wininit.exe", "services.exe", "spoolsv.exe", "islet.exe",
          "searchhost.exe", "msedgewebview2.exe", "nvcontainer.exe", "steam.exe", "phoneexperiencehost.exe",
          "com.docker.backend.exe", "vpnkit.exe", "wslrelay.exe", "dashost.exe", "lghub_agent.exe"}

PS_SNIPPET = r'''
# Islet: a line on the island when a command took 15 seconds or more
if (-not $global:IsletPromptWrapped) {
  $global:IsletPromptWrapped = $true
  $global:IsletOldPrompt = $function:prompt
  function global:prompt {
    $ok = $?
    $h = Get-History -Count 1
    if ($h -and $h.Id -ne $global:IsletLastId) {
      $global:IsletLastId = $h.Id
      $s = [int]($h.EndExecutionTime - $h.StartExecutionTime).TotalSeconds
      if ($s -ge 15) {
        $t = if ($ok) { 'Finished' } else { 'Failed' }
        $c = $h.CommandLine; if ($c.Length -gt 60) { $c = $c.Substring(0, 60) + '...' }
        $b = "$c  $([int]($s / 60))m $($s % 60)s"
        try { Invoke-RestMethod -TimeoutSec 1 "http://127.0.0.1:PORT/notify?title=$t&body=$([uri]::EscapeDataString($b))" | Out-Null } catch {}
      }
    }
    & $global:IsletOldPrompt
  }
}
'''


def run(args, cwd=None, timeout=6):
    """stdout of a command, or None if it's missing or failed."""
    try:
        r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW,
                           encoding="utf-8", errors="replace")
        return r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def ports():
    """[(port, pid, process name)] for local TCP servers that look like yours (dev servers, databases…)."""
    out, seen = [], set()
    try:
        conns = psutil.net_connections("tcp")
    except psutil.Error:
        return out
    for c in conns:
        if c.status != psutil.CONN_LISTEN or not c.pid or c.pid == os.getpid() or not c.laddr:
            continue
        port = c.laddr.port
        if port < 1024 or port >= 49152 or port in seen:
            continue
        try:
            name = psutil.Process(c.pid).name()
        except psutil.Error:
            continue
        if name.lower() in SYSTEM:
            continue
        seen.add(port)
        out.append((port, c.pid, name))
    return sorted(out)


def git_state(folder):
    """{'branch', 'dirty', 'ahead', 'behind'} or None when it isn't a git repository."""
    s = run(["git", "status", "--porcelain=v1", "-b"], cwd=folder) if folder and os.path.isdir(folder) else None
    if s is None:
        return None
    head, *files = s.splitlines()
    branch = head[3:].split("...")[0].replace("No commits yet on ", "")
    num = lambda word: int(head.split(word + " ")[1].split(",")[0].split("]")[0]) if word + " " in head else 0
    return {"branch": branch, "dirty": len(files), "ahead": num("ahead"), "behind": num("behind")}


def git_graph(folder, n=7):
    """The last n commits across all branches, laid out in lanes like `git log --graph`.
    Each row: {'hash', 'subject', 'author', 'time', 'refs', 'col', 'before', 'after'}; before/after are the
    lanes (commit hashes each lane waits for) above and below the row, so a painter can join them up."""
    s = run(["git", "log", "--all", "--topo-order", "-n", str(n),
             "--format=%H%x1f%P%x1f%s%x1f%an%x1f%ct%x1f%D"], cwd=folder) if folder and os.path.isdir(folder) else None
    if not s:
        return []
    rows, lanes = [], []
    for line in s.splitlines():
        parts = line.split("\x1f")
        if len(parts) < 6:
            continue
        h, parents, subject, author, ct, refs = parts[:6]
        parents = parents.split()
        before = list(lanes)
        if h not in lanes:
            lanes.append(h)                                  # a branch tip: new lane
        col = lanes.index(h)
        lanes = [x for i, x in enumerate(lanes) if x != h or i == col]   # branches that meet here end here
        if parents:
            lanes[col] = parents[0]
            for p in parents[1:]:                             # merge: second parents get their own lane
                if p not in lanes:
                    lanes.append(p)
        else:
            lanes.pop(col)                                    # root commit
        rows.append({"hash": h, "subject": subject, "author": author, "time": int(ct or 0),
                     "refs": [r.strip() for r in refs.split(",") if r.strip()], "parents": parents,
                     "col": col, "before": before, "after": list(lanes)})
    return rows


def line_changes(folder):
    """(lines added, lines removed) not yet committed, or None."""
    s = run(["git", "diff", "HEAD", "--shortstat"], cwd=folder) if folder and os.path.isdir(folder) else None
    if s is None:
        return None
    num = lambda word: int(s.split(word)[0].split(",")[-1].strip().split()[0]) if word in s else 0
    return num(" insertion"), num(" deletion")


def ci_state(folder):
    """The latest GitHub Actions run for the folder's repo via the gh CLI, or None."""
    s = run(["gh", "run", "list", "-L", "1", "--json", "status,conclusion,workflowName,headBranch"], cwd=folder,
            timeout=10) if folder and os.path.isdir(folder) else None
    try:
        runs = json.loads(s) if s else []
    except ValueError:
        return None
    return runs[0] if runs else None


def containers():
    """[(name, status)] of running Docker containers; None when Docker isn't running."""
    s = run(["docker", "ps", "--format", "{{.Names}}\t{{.Status}}"])
    return None if s is None else [tuple(l.split("\t", 1)) for l in s.splitlines() if "\t" in l]


class Watch:
    """Refreshes everything on a thread while the page is open: ports and git every 3 s, CI and Docker every 20 s."""

    def __init__(self, on_change):
        self.on_change, self.folder, self.on = on_change, "", False
        self.ports, self.git, self.ci, self.docker, self.graph, self.lines = [], None, None, None, [], None
        self.slow_at = 0.0

    def run(self, on, folder):
        if folder != self.folder:
            self.folder, self.slow_at, self.git, self.ci, self.graph, self.lines = folder, 0.0, None, None, [], None
        if on and not self.on:
            self.on = True
            threading.Thread(target=self._loop, daemon=True).start()
        self.on = on

    def refresh(self):
        self.slow_at = 0.0

    def _loop(self):
        while self.on:
            self.ports, self.git = ports(), git_state(self.folder)
            self.graph = git_graph(self.folder) if self.git else []
            self.lines = line_changes(self.folder) if self.git else None
            if time.monotonic() - self.slow_at > 20:
                self.slow_at = time.monotonic()
                self.ci, self.docker = ci_state(self.folder), containers()
            self.on_change()
            for _ in range(30):
                if not self.on or not self.slow_at:
                    break
                time.sleep(0.1)


def kill(pid):
    try:
        psutil.Process(pid).terminate()
        return True
    except psutil.Error:
        return False


def install_prompt_ping(port):
    """Add the snippet to the PowerShell profiles (5 and 7) once. Returns the profile paths it wrote."""
    docs = os.path.join(os.path.expanduser("~"), "Documents")
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0:   # My Documents (may be OneDrive)
            docs = buf.value
    except OSError:
        pass
    done = []
    for sub in ("WindowsPowerShell", "PowerShell"):
        path = os.path.join(docs, sub, "Microsoft.PowerShell_profile.ps1")
        old = open(path, encoding="utf-8-sig").read() if os.path.exists(path) else ""
        if "IsletPromptWrapped" not in old:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(PS_SNIPPET.replace("PORT", str(port)))
        done.append(path)
    return done


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    print("ports:", [(p, n) for p, _, n in ports()][:8])
    g = git_state(here)
    print("git:", g and {k: g[k] for k in ("dirty", "ahead", "behind")})
    print("docker:", "not running" if containers() is None else "running")
    assert git_state(os.path.expanduser("~\\nonexistent-folder")) is None
    # a tiny repo with a branch and a merge: lanes must split and join again
    import tempfile
    t = tempfile.mkdtemp()
    g = lambda *a: run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=t)
    g("init", "-q", "-b", "main")
    for msg in ("one", "two"):
        g("commit", "-q", "--allow-empty", "-m", msg)
    g("checkout", "-q", "-b", "side"); g("commit", "-q", "--allow-empty", "-m", "side work")
    g("checkout", "-q", "main"); g("commit", "-q", "--allow-empty", "-m", "three")
    g("merge", "-q", "--no-ff", "side", "-m", "merge side")
    rows = git_graph(t, 10)
    assert [r["subject"] for r in rows][0] == "merge side" and len(rows) == 5, [r["subject"] for r in rows]
    assert len(rows[0]["after"]) == 2 and rows[-1]["after"] == [], [(r["subject"], r["col"], len(r["after"])) for r in rows]
    assert all(r["hash"] in r["before"] or r["col"] == len(r["before"]) for r in rows)
    assert line_changes(t) == (0, 0)
    print("devtools ok")
