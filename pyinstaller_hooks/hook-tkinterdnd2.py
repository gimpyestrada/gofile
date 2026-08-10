# Overrides the stock hook-tkinterdnd2.py shipped in pyinstaller-hooks-contrib,
# which predates tkinterdnd2 0.5+'s separate Tcl 9 binaries and only ever
# collects the Tcl 8 directory (e.g. "win-x64"), never the "-tcl9" variant
# that TkinterDnD.py._require() selects when the running Tcl is >= 9.
# See TkinterDnD.py's own directory-selection logic, which this mirrors.
import os
import pathlib
import platform

from PyInstaller.utils.hooks import get_package_paths, logger


def _dir_name(system, machine):
    if system == "Windows":
        machine = os.environ.get("PROCESSOR_ARCHITECTURE", machine)

    dir_names = {
        "Darwin": {"arm64": "osx-arm64", "x86_64": "osx-x64"},
        "Linux": {"aarch64": "linux-arm64", "x86_64": "linux-x64"},
        "Windows": {"ARM64": "win-arm64", "AMD64": "win-x64", "x86": "win-x86"},
    }
    return dir_names.get(system, {}).get(machine)


def _tcl_major_version():
    import tkinter
    try:
        interp = tkinter.Tcl()
    except tkinter.TclError:
        return None
    return int(interp.eval("info tclversion").split(".")[0])


def _collect_platform_subdir(system, machine):
    datas = []
    binaries = []

    dir_name = _dir_name(system, machine)
    lib_suffixes = {"Darwin": "*.dylib", "Linux": "*.so", "Windows": "*.dll"}
    lib_suffix = lib_suffixes.get(system)

    if dir_name is None or lib_suffix is None:
        logger.warning(
            "hook-tkinterdnd2: unsupported platform (%s, %s)! Platform-specific directory will not be collected!",
            system, machine
        )
        return datas, binaries

    _, pkg_dir = get_package_paths("tkinterdnd2")

    tcl_major = _tcl_major_version()
    if tcl_major is not None and tcl_major >= 9:
        tcl9_dir = dir_name + "-tcl9"
        if (pathlib.Path(pkg_dir) / "tkdnd" / tcl9_dir).is_dir():
            dir_name = tcl9_dir

    dest_dir = os.path.join("tkinterdnd2", "tkdnd", dir_name)
    src_path = pathlib.Path(pkg_dir) / "tkdnd" / dir_name

    if not src_path.is_dir():
        logger.warning("hook-tkinterdnd2: platform-specific sub-directory %r does not exist!", str(src_path))
        return datas, binaries

    for entry in src_path.glob(lib_suffix):
        binaries.append((str(entry), dest_dir))
    for entry in src_path.glob("*.tcl"):
        datas.append((str(entry), dest_dir))

    return datas, binaries


datas, binaries = _collect_platform_subdir(platform.system(), platform.machine())
