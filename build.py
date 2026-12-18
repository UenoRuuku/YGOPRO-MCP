"""Build the upstream engine and local snapshot adapter with MSVC x64."""

import hashlib
import os
import subprocess
import urllib.request
from pathlib import Path

root = Path(__file__).resolve().parent
os.chdir(root)
if not Path("upstream/ocgcore/ocgapi.h").exists():
    subprocess.run(["git", "submodule", "update", "--init", "--depth", "1"], check=True)
vswhere = (
    Path(os.environ["ProgramFiles(x86)"])
    / "Microsoft Visual Studio/Installer/vswhere.exe"
)
vs = subprocess.check_output(
    [
        vswhere,
        "-latest",
        "-products",
        "*",
        "-requires",
        "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
        "-property",
        "installationPath",
    ],
    text=True,
).strip()
if not vs:
    raise SystemExit("Install MSVC x64 and Windows SDK")
Path("build").mkdir(exist_ok=True)
os.chdir("build")
archive = Path("lua.tar.gz")
if not archive.exists():
    urllib.request.urlretrieve("https://www.lua.org/ftp/lua-5.4.8.tar.gz", archive)
if (
    hashlib.sha256(archive.read_bytes()).hexdigest()
    != "4f18ddae154e793e46eeab727c59ef1c0c0c2b744e7b94219710d76f530629ae"
):
    raise SystemExit("Invalid Lua archive")
subprocess.run(["tar", "-xf", archive], check=True)
files = [p for p in Path("lua-5.4.8/src").glob("*.c") if p.stem not in ("lua", "luac")]
flags = "/nologo /MP /O2 /MT /DNDEBUG /D_CRT_SECURE_NO_WARNINGS"
Path("compile.cmd").write_text(rf'''@echo off
call "{vs}\VC\Auxiliary\Build\vcvars64.bat" || exit /b 1
cl {flags} /TP /EHsc /c {" ".join(map(str, files))} || exit /b 1
cl {flags} /EHsc /std:c++17 /DOCGCORE_EXPORT_FUNCTIONS /Ilua-5.4.8\src /I..\upstream\ocgcore /LD ..\snapshot.cpp ..\upstream\ocgcore\*.cpp {" ".join(p.stem + ".obj" for p in files)} /Fe:ygo.dll
''')
subprocess.run(["cmd", "/d", "/c", r".\compile.cmd"], check=True)
