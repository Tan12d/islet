"""
Islet installer / uninstaller.

Built into Islet-Setup.exe by build.py. Installs for the current user only (no admin rights needed):
  * app files     -> %LOCALAPPDATA%\\Programs\\Islet
  * Start menu    -> Islet shortcut (+ optional desktop shortcut)
  * Settings > Apps entry with a working Uninstall button
  * optional "Start with Windows"

Command line (used for testing / silent installs):
  Islet-Setup.exe [--dir PATH] [--silent] [--no-shortcuts] [--no-register] [--no-launch] [--startup]
  Islet-Setup.exe --uninstall [--silent]
"""

import argparse
import ctypes
import os
import shutil
import subprocess
import sys
import threading
import winreg
import zipfile

APP = "Islet"
APP_ID = "WinIsland"                 # matches the app's internal id (Run key, settings folder)
EXE = "Islet.exe"
UNINSTALLER = "Uninstall Islet.exe"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Islet"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NO_WINDOW = 0x08000000
DEFAULT_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Programs", APP)
START_MENU = os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs", f"{APP}.lnk")
DESKTOP = os.path.join(os.path.expanduser("~"), "Desktop", f"{APP}.lnk")
SETTINGS_DIR = os.path.join(os.environ.get("APPDATA", ""), APP_ID)


def resource(name):
    return os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), name)


def read_version():
    try:
        with open(resource("version.txt"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return "0.0.0"


VERSION = read_version()


# --------------------------------------------------------------------------- #
# steps
# --------------------------------------------------------------------------- #
def stop_running_islet():
    """Close Islet whether it runs as Islet.exe or from the Python source version."""
    subprocess.run(["taskkill", "/IM", EXE, "/F"], capture_output=True, creationflags=NO_WINDOW)
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' OR Name='python.exe'\" | "
          "Where-Object { $_.CommandLine -like '*island.py*' } | "
          "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, creationflags=NO_WINDOW)


def make_shortcut(path, target, workdir, icon):
    ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK);"
          "$s.TargetPath=$env:TGT;$s.WorkingDirectory=$env:WD;$s.IconLocation=$env:ICO+',0';"
          "$s.Description='Islet - a little island for the top of your screen';$s.Save()")
    env = dict(os.environ, LNK=path, TGT=target, WD=workdir, ICO=icon)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, capture_output=True,
                   creationflags=NO_WINDOW)


def shortcut_points_into(lnk, folder):
    if not os.path.exists(lnk):
        return False
    ps = "(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK).TargetPath"
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=dict(os.environ, LNK=lnk),
                         capture_output=True, text=True, creationflags=NO_WINDOW).stdout.strip()
    return bool(out) and os.path.normcase(os.path.abspath(out)).startswith(
        os.path.normcase(os.path.abspath(folder)) + os.sep)


def dir_size_kb(path):
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total // 1024


def install(target, desktop=False, startup=False, shortcuts=True, register=True, progress=None):
    report = progress or (lambda frac, text: None)
    report(0.02, "Closing Islet if it's running…")
    stop_running_islet()

    report(0.08, "Removing the previous version…")
    if os.path.isdir(target):
        for name in os.listdir(target):
            p = os.path.join(target, name)
            try:
                shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
            except OSError:
                pass
    os.makedirs(target, exist_ok=True)

    with zipfile.ZipFile(resource("payload.zip")) as z:
        members = z.infolist()
        for i, m in enumerate(members):
            z.extract(m, target)
            if i % 25 == 0:
                report(0.1 + 0.75 * i / len(members), "Copying files…")

    report(0.88, "Adding shortcuts…")
    exe = os.path.join(target, EXE)
    icon = os.path.join(target, "_internal", "assets", "islet.ico")
    if not os.path.exists(icon):
        icon = exe
    small = resource("uninstall.exe")   # a small uninstall-only build of this program
    if os.path.exists(small):
        shutil.copy2(small, os.path.join(target, UNINSTALLER))
    elif getattr(sys, "frozen", False):
        shutil.copy2(sys.executable, os.path.join(target, UNINSTALLER))
    if shortcuts:
        make_shortcut(START_MENU, exe, target, icon)
        if desktop:
            make_shortcut(DESKTOP, exe, target, icon)

    if register:
        report(0.94, "Registering with Windows…")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
            values = {
                "DisplayName": APP, "DisplayVersion": VERSION, "Publisher": APP, "DisplayIcon": icon,
                "InstallLocation": target, "UninstallString": f'"{os.path.join(target, UNINSTALLER)}" --uninstall',
                "QuietUninstallString": f'"{os.path.join(target, UNINSTALLER)}" --uninstall --silent',
            }
            for name, val in values.items():
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, val)
            for name in ("NoModify", "NoRepair"):
                winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD, dir_size_kb(target))
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if startup:
                winreg.SetValueEx(k, APP_ID, 0, winreg.REG_SZ, f'"{exe}"')
            else:
                try:  # drop an old "start with Windows" entry that pointed at the Python version
                    winreg.DeleteValue(k, APP_ID)
                except OSError:
                    pass
    report(1.0, "Done")
    return exe


def uninstall(remove_settings=False):
    target = os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) else DEFAULT_DIR
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
            target = winreg.QueryValueEx(k, "InstallLocation")[0] or target
    except OSError:
        pass
    subprocess.run(["taskkill", "/IM", EXE, "/F"], capture_output=True, creationflags=NO_WINDOW)
    for lnk in (START_MENU, DESKTOP):
        if shortcut_points_into(lnk, target):  # never delete a shortcut the user made to something else
            try:
                os.remove(lnk)
            except OSError:
                pass
    for key, value in ((RUN_KEY, APP_ID),):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, value)
        except OSError:
            pass
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except OSError:
        pass
    if remove_settings:
        shutil.rmtree(SETTINGS_DIR, ignore_errors=True)
    # this program lives inside the folder, so remove the folder a moment after it exits
    if os.path.basename(target).lower() == APP.lower() and os.path.isdir(target):
        subprocess.Popen(f'cmd /c ping 127.0.0.1 -n 3 > nul & rmdir /s /q "{target}"',
                         creationflags=NO_WINDOW, close_fds=True)


# --------------------------------------------------------------------------- #
# window
# --------------------------------------------------------------------------- #
BG, CARD, FG, SUB, BLUE = "#1e1e20", "#2c2c2e", "#f2f2f7", "#9a9aa2", "#0a84ff"


def run_gui(mode, args):
    import tkinter as tk
    from tkinter import filedialog, ttk

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    root.title(f"{APP} Setup" if mode == "install" else f"Uninstall {APP}")
    root.configure(bg=BG)
    root.resizable(False, False)
    try:
        root.iconbitmap(resource("islet.ico"))
    except Exception:
        pass
    scale = root.winfo_fpixels("1i") / 96
    W, H = int(520 * scale), int(400 * scale)
    root.geometry(f"{W}x{H}+{(root.winfo_screenwidth() - W) // 2}+{(root.winfo_screenheight() - H) // 3}")
    try:  # dark title bar + rounded corners on Windows 11
        root.update()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        for attr, val in ((20, 1), (33, 2)):
            v = ctypes.c_int(val)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:
        pass

    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("Islet.Horizontal.TProgressbar", troughcolor=CARD, background=BLUE, bordercolor=CARD,
                    lightcolor=BLUE, darkcolor=BLUE, thickness=int(6 * scale))
    font = ("Segoe UI Variable Display", 10)
    body = tk.Frame(root, bg=BG)
    body.pack(fill="both", expand=True, padx=int(28 * scale), pady=int(22 * scale))

    try:
        logo = tk.PhotoImage(file=resource("islet-128.png"))
        factor = max(1, round(128 / (76 * scale)))
        logo = logo.subsample(factor, factor)
        tk.Label(body, image=logo, bg=BG).pack(anchor="w")
        root._logo = logo
    except Exception:
        pass
    title = tk.Label(body, bg=BG, fg=FG, font=("Segoe UI Variable Display", 18, "bold"), anchor="w")
    title.pack(fill="x", pady=(int(8 * scale), 0))
    sub = tk.Label(body, bg=BG, fg=SUB, font=font, anchor="w", justify="left", wraplength=int(460 * scale))
    sub.pack(fill="x")

    opts = tk.Frame(body, bg=BG)
    opts.pack(fill="x", pady=(int(14 * scale), 0))
    bar = ttk.Progressbar(body, style="Islet.Horizontal.TProgressbar", maximum=1.0)
    status = tk.Label(body, bg=BG, fg=SUB, font=("Segoe UI Variable Display", 9), anchor="w")
    buttons = tk.Frame(body, bg=BG)
    buttons.pack(side="bottom", fill="x")

    def button(text, cmd, primary=True):
        b = tk.Button(buttons, text=text, command=cmd, font=("Segoe UI Variable Display", 10, "bold"),
                      bg=BLUE if primary else CARD, fg="white", activebackground="#409cff" if primary else "#3a3a3c",
                      activeforeground="white", relief="flat", bd=0, padx=int(18 * scale), pady=int(6 * scale),
                      cursor="hand2")
        b.pack(side="right", padx=(int(8 * scale), 0))
        return b

    def check(text, var):
        tk.Checkbutton(opts, text=text, variable=var, bg=BG, fg=FG, selectcolor=CARD, activebackground=BG,
                       activeforeground=FG, font=font, anchor="w", bd=0, highlightthickness=0).pack(fill="x")

    if mode == "uninstall":
        title.config(text=f"Uninstall {APP}?")
        sub.config(text="Islet will be closed and removed from this PC, including its Start menu and desktop "
                        "shortcuts.")
        keep = tk.BooleanVar(value=False)
        check("Also delete my Islet settings and shelf list", keep)

        def do_uninstall():
            uninstall(remove_settings=keep.get())
            title.config(text=f"{APP} was removed")
            sub.config(text="Thanks for trying it out.")
            opts.pack_forget()
            for w in buttons.winfo_children():
                w.destroy()
            button("Close", root.destroy)

        button("Uninstall", do_uninstall)
        button("Cancel", root.destroy, primary=False)
        root.mainloop()
        return

    title.config(text=f"Install {APP} {VERSION}")
    sub.config(text="A little island for the top of your screen: music, calendar, shelf, timers and more.")
    target = tk.StringVar(value=args.dir or DEFAULT_DIR)
    loc = tk.Frame(opts, bg=CARD)
    loc.pack(fill="x", pady=(0, int(10 * scale)))
    tk.Label(loc, textvariable=target, bg=CARD, fg=SUB, font=("Segoe UI Variable Display", 9), anchor="w").pack(
        side="left", fill="x", expand=True, padx=int(10 * scale), pady=int(7 * scale))

    def browse():
        d = filedialog.askdirectory(initialdir=os.path.dirname(target.get()))
        if d:
            target.set(os.path.join(os.path.normpath(d), APP))

    tk.Button(loc, text="Change…", command=browse, bg=CARD, fg=FG, relief="flat", bd=0, font=font,
              activebackground="#3a3a3c", activeforeground=FG, cursor="hand2").pack(side="right",
                                                                                   padx=int(8 * scale))
    desktop = tk.BooleanVar(value=True)
    startup = tk.BooleanVar(value=True)
    launch = tk.BooleanVar(value=True)
    check("Create a desktop shortcut", desktop)
    check("Start Islet when I sign in to Windows", startup)
    check("Open Islet when setup finishes", launch)

    def do_install():
        for w in buttons.winfo_children():
            w.configure(state="disabled")
        opts.pack_forget()
        bar.pack(fill="x", pady=(int(18 * scale), int(6 * scale)))
        status.pack(fill="x")
        result = {}

        def work():
            try:
                result["exe"] = install(target.get(), desktop.get(), startup.get(),
                                        progress=lambda f, t: root.after(0, lambda: (bar.config(value=f),
                                                                                     status.config(text=t))))
            except Exception as exc:  # show the problem instead of failing silently
                result["error"] = str(exc)
            root.after(0, finished)

        def finished():
            for w in buttons.winfo_children():
                w.destroy()
            if "error" in result:
                title.config(text="Setup couldn't finish")
                sub.config(text=result["error"])
                button("Close", root.destroy)
                return
            title.config(text=f"{APP} is installed")
            sub.config(text="Find it in the Start menu. Hover over the top-centre of your screen to open the island. "
                            "Right-click it for Settings.")
            bar.pack_forget()
            status.pack_forget()
            if launch.get():
                subprocess.Popen([result["exe"]], cwd=os.path.dirname(result["exe"]), close_fds=True)
            button("Done", root.destroy)

        threading.Thread(target=work, daemon=True).start()

    button("Install", do_install)
    button("Cancel", root.destroy, primary=False)
    root.mainloop()


def main():
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--silent", action="store_true")
    ap.add_argument("--dir")
    ap.add_argument("--no-shortcuts", action="store_true")
    ap.add_argument("--no-register", action="store_true")
    ap.add_argument("--no-launch", action="store_true")
    ap.add_argument("--startup", action="store_true")
    ap.add_argument("--desktop", action="store_true")
    args, _ = ap.parse_known_args()
    if args.uninstall:
        if args.silent:
            uninstall()
        else:
            run_gui("uninstall", args)
        return
    if not os.path.exists(resource("payload.zip")):   # the small uninstaller has nothing to install
        run_gui("uninstall", args)
        return
    if args.silent:
        exe = install(args.dir or DEFAULT_DIR, desktop=args.desktop, startup=args.startup,
                      shortcuts=not args.no_shortcuts, register=not args.no_register)
        if not args.no_launch:
            subprocess.Popen([exe], cwd=os.path.dirname(exe), close_fds=True)
        return
    run_gui("install", args)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # a windowed exe has no console, so report problems visibly
        import traceback
        log = os.path.join(os.environ.get("TEMP", "."), "islet-setup-error.txt")
        with open(log, "w", encoding="utf-8") as f:
            traceback.print_exc(file=f)
        ctypes.windll.user32.MessageBoxW(None, f"Islet Setup ran into a problem.\n\nDetails were saved to:\n{log}",
                                         "Islet Setup", 0x10)
