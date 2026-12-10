"""
Builds Islet into a real Windows program.

  dist\\Islet\\Islet.exe     the app (no Python needed)
  dist\\Islet-Setup.exe      one-file installer you can share

Run:  .venv\\Scripts\\python.exe build.py      (or double-click "Build Installer.bat")
"""

import os
import re
import shutil
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(ROOT, "build")
DIST = os.path.join(ROOT, "dist")
ICON = os.path.join(ROOT, "assets", "islet.ico")


def run(args):
    print(">", " ".join(os.path.basename(a) if os.path.isabs(a) else a for a in args), flush=True)
    subprocess.check_call(args, cwd=ROOT)


def version():
    with open(os.path.join(ROOT, "island.py"), encoding="utf-8") as f:
        return re.search(r'^VERSION = "([^"]+)"', f.read(), re.M).group(1)


UNUSED_QT = re.compile(
    r"^(Qt6(Quick3D|QuickControls2|QuickDialogs2|QuickLayouts|QuickEffects|QuickParticles|QuickShapes|QuickTimeline|"
    r"QuickVectorImage|LabsStyleKit|Labs\w+|ShaderTools|Pdf\w*|Charts\w*|DataVisualization\w*|Graphs\w*|3D\w*|"
    r"SpatialAudio|Designer\w*|Bluetooth|Nfc|Sensors\w*|SerialPort|SerialBus|Location|"
    r"RemoteObjects\w*|Scxml\w*|StateMachine\w*|TextToSpeech|VirtualKeyboard\w*|HttpServer|Test|"
    r"Sql|Help|UiTools|Concurrent|Xml|Svg\w*|Protobuf\w*|Grpc\w*)\.dll|opengl32sw\.dll|d3dcompiler_47\.dll)$")


def trim(qt_dir):
    """Delete Qt files Islet doesn't use. The web engine (YouTube videos) and its dependencies stay."""
    before = folder_mb(qt_dir)
    shutil.rmtree(os.path.join(qt_dir, "qml"), ignore_errors=True)
    tr = os.path.join(qt_dir, "translations")
    if os.path.isdir(tr):  # keep only English for the web engine
        for root, _, files in os.walk(tr):
            for name in files:
                if name not in ("en-US.pak",):
                    os.remove(os.path.join(root, name))
    for name in os.listdir(qt_dir):
        if UNUSED_QT.match(name):
            os.remove(os.path.join(qt_dir, name))
    print(f"Trimmed Qt: {before:.0f} MB -> {folder_mb(qt_dir):.0f} MB", flush=True)


def folder_mb(path):
    return sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(path) for f in fs) / 1024 ** 2


def main():
    ver = version()
    print(f"Building Islet {ver}", flush=True)
    targets = [os.path.join(DIST, "Islet-Setup.exe")]
    if "--setup-only" not in sys.argv:
        targets.append(os.path.join(DIST, "Islet"))
    for d in targets:
        if os.path.isdir(d):
            shutil.rmtree(d)
        elif os.path.exists(d):
            os.remove(d)
    os.makedirs(BUILD, exist_ok=True)

    setup_only = "--setup-only" in sys.argv and os.path.exists(os.path.join(DIST, "Islet", "Islet.exe"))
    if setup_only:
        print("Reusing dist/Islet (--setup-only)", flush=True)
    else:
        build_app()
    pack_and_setup(ver)


def build_app():
    # 1. the app itself: a folder with Islet.exe (starts faster and is more reliable than a one-file exe)
    run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--name", "Islet",   # --clean: a stale cache once shipped old code
         "--icon", ICON, "--add-data", f"{os.path.join(ROOT, 'assets')};assets",
         "--collect-submodules", "winrt", "--exclude-module", "tkinter",
         "--distpath", DIST, "--workpath", os.path.join(BUILD, "app"), "--specpath", BUILD,
         os.path.join(ROOT, "island.py")])

    # 1b. strip Qt parts Islet never uses (3D, QML, extra styles, PDF, other languages...)
    trim(os.path.join(DIST, "Islet", "_internal", "PySide6"))



def pack_and_setup(ver):
    # 2. pack it up for the installer
    payload = os.path.join(BUILD, "payload.zip")
    app_dir = os.path.join(DIST, "Islet")
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for root, _, files in os.walk(app_dir):
            for name in files:
                full = os.path.join(root, name)
                z.write(full, os.path.relpath(full, app_dir))
    with open(os.path.join(BUILD, "version.txt"), "w", encoding="utf-8") as f:
        f.write(ver)

    # 3a. a small uninstall-only exe (no app inside), copied into the install folder
    common = [os.path.join(BUILD, "version.txt"), os.path.join(ROOT, "assets", "png", "islet-128.png"), ICON]
    un = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed", "--name", "uninstall",
          "--icon", ICON, "--distpath", os.path.join(BUILD, "un"), "--workpath", os.path.join(BUILD, "unwork"),
          "--specpath", BUILD]
    for d in common:
        un += ["--add-data", f"{d};."]
    run(un + [os.path.join(ROOT, "installer.py")])

    # 3b. the installer: one exe that carries the app (and the small uninstaller) inside
    data = [payload, os.path.join(BUILD, "un", "uninstall.exe")] + common
    args = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed", "--name", "Islet-Setup",
            "--icon", ICON, "--distpath", DIST, "--workpath", os.path.join(BUILD, "setup"), "--specpath", BUILD]
    for d in data:
        args += ["--add-data", f"{d};."]
    run(args + [os.path.join(ROOT, "installer.py")])

    size = os.path.getsize(os.path.join(DIST, "Islet-Setup.exe")) / 1024 ** 2
    print(f"\nDone: dist\\Islet-Setup.exe ({size:.0f} MB)", flush=True)


if __name__ == "__main__":
    main()
