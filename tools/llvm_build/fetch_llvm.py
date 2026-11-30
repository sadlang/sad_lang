"""Download the prebuilt pinned LLVM package for this machine (Q-7)."""

# سكربتُ التنزيل الواحد: لا يبني المتطوّعُ LLVM أبدًا (ق‑٧)، بل ينزّل حزمةَ منصّته من إصدار llvm-<version>-<revision>
# في هذا المستودع، ويتحقّق من بصمتها المثبَّتة في الوصفة، ثمّ يفكّها.
# الاستعمال:
#   python tools/llvm_build/fetch_llvm.py --dest C:\llvm
#   python tools/llvm_build/fetch_llvm.py --dest ~/llvm --host linux-arm64
#   python tools/llvm_build/fetch_llvm.py --dest ~/llvm --archive sad-llvm-23.1.3-1-linux-x64.tar.xz   (بلا إنترنت)
#   python tools/llvm_build/fetch_llvm.py --dest ~/llvm --verify   (ويُفحص المفكوكُ بفحوص البناء، كما في البوّابة)
#
# البصمةُ في [package] من llvm_build.toml هي الفحصُ الإلزاميّ. والتحقّقُ من شهادة المنشأ إضافيّ لمن عنده gh:
#   gh attestation verify sad-llvm-23.1.3-1-linux-x64.tar.xz -R sadlang/sad_lang

import argparse
import ctypes
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

# tomllib، وفكُّ tar بالمرشِّح data، في Python 3.11.4 فما بعده. ويُقال ذلك قبل أن يفشل الاستيرادُ بالإنجليزيّة.
if sys.version_info < (3, 11, 4):
    print(f"fetch_llvm.py: يحتاج Python 3.11.4 أو أحدث، والموجود {sys.version.split()[0]}", file=sys.stderr)
    sys.exit(1)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_llvm as recipe_tools  # noqa: E402

REPO = "https://github.com/sadlang/sad_lang"


def native_machine(system: str, machine: str) -> str:
    # معالجُ الجهاز لا معالجُ Python: فـPython بمعالج x64 يُحاكى على Windows ARM وتحت Rosetta على Mac،
    # ويقول platform.machine() فيهما «AMD64» و«x86_64»، فتُنزَّل حزمةُ المعمارية الخاطئة.
    if system == "Windows" and hasattr(ctypes, "windll"):
        from ctypes import wintypes
        process, native = ctypes.c_ushort(0), ctypes.c_ushort(0)
        kernel32 = ctypes.WinDLL("kernel32")
        # أنواعُ المعاملات صريحة: المقبضُ بعرض المؤشّر، لا int بـ32 بتًّا.
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.GetCurrentProcess.argtypes = []
        is_wow64_process2 = getattr(kernel32, "IsWow64Process2", None)
        if is_wow64_process2 is not None:
            is_wow64_process2.restype = wintypes.BOOL
            is_wow64_process2.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_ushort),
                                          ctypes.POINTER(ctypes.c_ushort)]
        if is_wow64_process2 and is_wow64_process2(kernel32.GetCurrentProcess(), ctypes.byref(process),
                                                    ctypes.byref(native)):
            return {0xAA64: "arm64", 0x8664: "amd64"}.get(native.value, machine)
    if system == "Darwin" and machine == "x86_64":
        translated = subprocess.run(["sysctl", "-n", "sysctl.proc_translated"],
                                    capture_output=True, text=True).stdout.strip()
        if translated == "1":
            return "arm64"
    return machine


def this_host() -> str:
    system = {"Windows": "windows", "Linux": "linux", "Darwin": "macos"}.get(platform.system())
    machine = native_machine(platform.system(), platform.machine().lower())
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(machine)
    if system is None or arch is None:
        recipe_tools.fail(f"لا حزمةَ لهذا النظام: {platform.system()} {platform.machine()}")
    return f"{system}-{arch}"


IS_WINDOWS = os.name == "nt"
# أقصى المسار على Windows ما لم تُفعَّل المساراتُ الطويلة: ٢٥٩ للملفّ بلا المحرف الصفريّ، والمجلّدُ أقصرُ منه
# باثني عشر (٢٤٧)، فهو العتبة.
MAX_PATH = 259
MAX_DIR = MAX_PATH - 12


def long_paths_enabled() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:
            return winreg.QueryValueEx(key, "LongPathsEnabled")[0] == 1
    except OSError:
        return False


def path_too_long(error: OSError) -> bool:
    # فكٌّ فشل لأنّ مسارَ ملفٍّ في الحزمة تحت المجلّد المختار تجاوز حدَّ Windows. وفي الحزمة مساراتٌ عميقة
    # (include/llvm/ExecutionEngine/Orc/TargetProcess/...)، فيتجاوزه مجلّدٌ طويل.
    return (IS_WINDOWS and isinstance(error, FileNotFoundError) and len(str(error.filename or "")) > MAX_DIR
            and not long_paths_enabled())


def too_long(dest: Path, archive: Path | None = None) -> None:
    command = f"  python tools/llvm_build/fetch_llvm.py --dest C:\\llvm"
    recipe_tools.fail(f"مسارٌ تحت {dest} يتجاوز حدَّ Windows، والمساراتُ الطويلة معطّلةٌ فيه. "
                      "اختر مجلّدًا قصيرًا بحروفٍ لاتينيّة" +
                      (f". والحزمةُ منزَّلةٌ فلا تُنزَّل ثانية:\n{command} --archive {archive}" if archive
                       else f":\n{command}"))


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Download the prebuilt pinned LLVM (Q-7).")
    parser.add_argument("--dest", required=True, type=Path, help="المجلّدُ الذي تُفكّ فيه الحزمة")
    parser.add_argument("--host", choices=recipe_tools.HOSTS, help="المنصّة (الافتراضيّ: هذا الجهاز)")
    parser.add_argument("--archive", type=Path, help="حزمةٌ منزَّلةٌ من قبل، فلا تنزيل")
    parser.add_argument("--verify", action="store_true",
                        help="يُفحص المفكوكُ بفحوص البناء نفسِها، على منصّته (llvm-config ومكتباتُ الكاشفات وglibc)")
    args = parser.parse_args()

    recipe, _ = recipe_tools.load_recipe()
    host = args.host or this_host()
    release = recipe_tools.release_name(recipe)
    name = f"sad-llvm-{release}-{host}"
    sha256 = recipe.get("package", {}).get(host)
    if not sha256:
        recipe_tools.fail(f"لم تُنشر حزمةُ {host} للإصدار llvm-{release} بعد، فلا بصمةَ لها في [package] من الوصفة")

    # abspath لا resolve: مجلّدٌ قصيرٌ بـsubst أو بوصلةٍ يبقى قصيرًا.
    dest = Path(os.path.abspath(args.dest.expanduser()))
    if (dest / name).exists():
        recipe_tools.fail(f"الحزمةُ مفكوكةٌ من قبل: {dest / name}")
    if args.archive:
        archive = Path(os.path.abspath(args.archive))
        actual = recipe_tools.sha256_of(archive)
        if actual != sha256:
            recipe_tools.fail(f"بصمةُ {archive.name} لا تطابق الوصفة:\n  المتوقَّع {sha256}\n  الموجود   {actual}")
    else:
        url = f"{REPO}/releases/download/llvm-{release}/{name}.tar.xz"
        partial = dest / f"dl-{release}" / f"{name}.tar.xz.part"
        if IS_WINDOWS and len(str(partial)) > MAX_PATH and not long_paths_enabled():
            too_long(dest)
        archive = recipe_tools.fetch(url, sha256, dest / f"dl-{release}")
    # المجلّدُ في الحزمة باسمها المنشور، وإن أُعيدت تسميةُ الملفّ المنقول بلا إنترنت.
    try:
        root = recipe_tools.extract(archive, dest, lambda rel: True, root_name=name)
    except OSError as error:
        if not path_too_long(error):
            raise
        # الفكُّ الناقصُ غيغابايتات، ولن يُعاد في هذا المجلّد.
        shutil.rmtree(dest / f"{name}.partial", ignore_errors=True)
        too_long(dest, archive)
    if args.verify:
        # ما فحصه البناءُ على جهازه قبل الحزم، يُفحص هنا بعد التنزيل والفكّ على جهازٍ آخر.
        recipe_tools.verify(recipe, recipe_tools.host_entry(recipe, host), root)
    recipe_tools.log(f"تمّ. LLVM {recipe['llvm']['version']} في {root}، وllvm-config في {root / 'bin'}")


if __name__ == "__main__":
    main()
