"""Write the licenses of everything bundled into the .exe to one file."""
import importlib.metadata as metadata
import sys
from pathlib import Path

BUILD_ONLY = {"pip", "setuptools", "pyinstaller", "pyinstaller-hooks-contrib", "altgraph", "pefile",
              "pywin32-ctypes", "packaging"}
NOT_BUNDLED = {"scapy", "asyncclick"}  # excluded in build_exe.ps1
NAMES = ("license", "licence", "copying", "notice")


def license_name(info) -> str:
    if info.get("License-Expression"):
        return info["License-Expression"]
    for item in info.get_all("Classifier") or []:
        if item.startswith("License ::"):
            return item.rsplit(" :: ", 1)[-1]
    return (info.get("License") or "see its project page").splitlines()[0]


def main() -> None:
    packages = sorted((d for d in metadata.distributions() if d.metadata["Name"].lower() not in BUILD_ONLY | NOT_BUNDLED),
                      key=lambda d: d.metadata["Name"].lower())
    out = ["Battery Plug Guard for Windows: third-party licenses", "",
           "Battery Plug Guard Copyright (c) 2026 Debashish Pradhan.",
           "BatteryPlugGuard.exe bundles the software below. Because it includes GPL libraries, the .exe as a",
           "whole is distributed under the GNU General Public License version 3. Battery Plug Guard's own",
           "source code is also available under the MIT License:",
           "https://github.com/deba608/battery-plug-guard", "",
           "The source code of each library is available on PyPI at the version listed.", ""]
    for dist in packages:
        name, version = dist.metadata["Name"], dist.version
        out.append(f"{name} {version}: {license_name(dist.metadata)}")
        out.append(f"    https://pypi.org/project/{name}/{version}/")
    out += [f"Python {sys.version.split()[0]}: Python Software Foundation License",
            "    https://www.python.org/downloads/source/", ""]
    texts = [("Python", Path(sys.base_prefix) / "LICENSE.txt")]
    for dist in packages:
        for file in dist.files or []:
            if file.name.lower().startswith(NAMES) and file.suffix.lower() in ("", ".txt", ".md", ".rst"):
                texts.append((f"{dist.metadata['Name']} {dist.version}", Path(dist.locate_file(file))))
    for title, path in texts:
        if path.is_file():
            out += ["=" * 80, f"{title}: {path.name}", "=" * 80,
                    path.read_text(encoding="utf-8", errors="replace").strip(), ""]
    Path(sys.argv[1]).write_text("\n".join(out), encoding="utf-8")
    print(f"{len(packages)} libraries, {len(texts)} license files")


if __name__ == "__main__":
    main()
