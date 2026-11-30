"""Tests for the LLVM build scripts and llvm.yml's decisions, offline, in seconds (Q-7)."""

# اختباراتُ سكربتَي LLVM بلا بناءٍ ولا إنترنت: المرشِّحان، وتعريفاتُ cmake، واتّساقُ الوصفة لكلّ منصّة،
# والحزمُ والفكُّ ذهابًا وإيابًا، والتنزيلُ والاستئنافُ من خادمٍ محلّيّ، وتعرُّفُ المنصّة.
# فيُمسك هنا في ثوانٍ ما كان سيُكتشف بعد ساعاتٍ في llvm.yml.
# التشغيل: python -m unittest tools/llvm_build/test_build_llvm.py

import contextlib
import faulthandler
import hashlib
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_llvm  # noqa: E402
import ci_decide  # noqa: E402
import fetch_llvm  # noqa: E402
import hosts_matrix  # noqa: E402

SHA256 = re.compile(r"^[0-9a-f]{64}$")
# log الحقيقيّ، قبل أن تستبدله quiet: لما يُقرأ من stdout كلِّه.
REAL_LOG = build_llvm.log


def quiet():
    # السكربتان يطبعان بالعربيّة، ولا يُراد ذلك في مخرَج الاختبار. وfail يكتب إلى stderr ثمّ يخرج.
    stack = contextlib.ExitStack()
    stack.enter_context(mock.patch.object(build_llvm, "log"))
    err = io.StringIO()
    stack.enter_context(contextlib.redirect_stderr(err))
    return stack, err


def can_symlink(where: Path) -> bool:
    # الروابطُ الرمزيّة على Windows تحتاج صلاحيةً أو وضعَ المطوّر.
    probe = where / "probe_link"
    try:
        os.symlink("target", probe)
    except (OSError, NotImplementedError):
        return False
    probe.unlink()
    return True


class Temp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="sad_llvm_")
        self.tmp = Path(self._tmp.name)
        self.stack, self.err = quiet()

    def tearDown(self) -> None:
        self.stack.close()
        self._tmp.cleanup()

    def fails(self, call, *args, want: str = "") -> None:
        with self.assertRaises(SystemExit) as caught:
            call(*args)
        self.assertEqual(caught.exception.code, 1)
        self.assertIn(want, self.err.getvalue())


class Filters(unittest.TestCase):
    def test_keep_source(self) -> None:
        keep = build_llvm.keep_source(["clang", "lld"])
        for rel in ("llvm/CMakeLists.txt", "llvm/lib/IR/Core.cpp", "cmake/Modules/x.cmake",
                    "third-party/siphash/x.h", "libunwind/include/mach-o/compact_unwind_encoding.h",
                    "libc/shared/math.h", "libc/src/__support/CPP/bit.h",
                    "clang/lib/Sema/Sema.cpp", "lld/ELF/Driver.cpp", "llvm/utils/lit/lit.py",
                    # lld/CMakeLists.txt يضيف docs بلا شرط، فيبقى CMakeLists.txt وحده من مجلّدات الوثائق والاختبارات.
                    "lld/docs/CMakeLists.txt", "llvm/test/CMakeLists.txt"):
            self.assertTrue(keep(rel), rel)
        for rel in ("llvm/test/CodeGen/x.ll", "llvm/unittests/IR/x.cpp", "llvm/docs/index.rst",
                    "clang/test/x.c", "clang/docs/x.rst", "mlir/lib/x.cpp", "clang-tools-extra/x",
                    "lld/docs/x.rst", "llvm/test/sub/CMakeLists.txt", "libc/test/src/x.cpp", "libc/docs/x.rst",
                    "README.md", ""):
            self.assertFalse(keep(rel), rel)

    def test_keep_source_without_projects(self) -> None:
        keep = build_llvm.keep_source([])
        self.assertTrue(keep("llvm/lib/x.cpp"))
        self.assertFalse(keep("clang/lib/x.cpp"))
        self.assertFalse(keep("lld/ELF/x.cpp"))

    def test_keep_bootstrap(self) -> None:
        keep = build_llvm.keep_bootstrap
        for rel in ("bin/clang", "bin/clang++", "bin/clang-23", "bin/clang-cl.exe", "bin/lld-link.exe",
                    "bin/llvm-lib.exe", "bin/llvm-mt.exe", "bin/clang-format", "bin/ld.lld",
                    "lib/clang/23/include/stddef.h",
                    "lib/x86_64-unknown-linux-gnu/libc++.a",
                    "lib/aarch64-unknown-linux-gnu/libc++abi.a",
                    "include/c++/v1/vector",
                    "include/x86_64-unknown-linux-gnu/c++/v1/__config_site"):
            self.assertTrue(keep(rel), rel)
        for rel in ("bin/mlir-opt", "bin/flang", "bin/flang-new", "bin/bbc", "bin/fir-opt", "bin/tco",
                    "bin/llvm-bolt", "bin/perf2bolt", "bin/merge-fdata", "bin/clangd",
                    "lib/libLLVMCore.a", "lib/cmake/llvm/LLVMConfig.cmake", "lib/libclang.so",
                    "lib/x86_64-unknown-linux-gnu",
                    "include/llvm/IR/Module.h", "include/clang/AST/Decl.h", "share/man/x", "libexec/x"):
            self.assertFalse(keep(rel), rel)


    def test_keep_bootstrap_for_macos_drops_libcxx_headers(self) -> None:
        # على macOS يُربط بمكتبة C++ في النظام، فلا تُفكّ ترويساتُ libc++ 23.
        for host in ("macos-arm64", "macos-x64"):
            keep = build_llvm.keep_bootstrap_for(host)
            self.assertFalse(keep("include/c++/v1/vector"), host)
            self.assertTrue(keep("bin/clang"), host)
            self.assertTrue(keep("lib/clang/23/include/stddef.h"), host)
        for host in ("linux-x64", "linux-arm64", "windows-x64", "windows-arm64"):
            self.assertTrue(build_llvm.keep_bootstrap_for(host)("include/c++/v1/vector"), host)

    def test_source_projects(self) -> None:
        common = {"LLVM_ENABLE_PROJECTS": "", "LLVM_ENABLE_RUNTIMES": ""}
        self.assertEqual(build_llvm.source_projects(common), [])
        recipe, _ = build_llvm.load_recipe()
        mac = {**recipe["cmake"], **recipe["host"]["macos-x64"]["cmake"]}
        self.assertEqual(set(build_llvm.source_projects(mac)),
                         {"clang", "clang-tools-extra", "lld", "compiler-rt", "runtimes"})
        linux = {**recipe["cmake"], **recipe["host"]["linux-x64"].get("cmake", {})}
        self.assertEqual(build_llvm.source_projects(linux), [])


class Definitions(unittest.TestCase):
    RECIPE = {
        "llvm": {"targets": ["X86", "AArch64"]},
        "cmake": {"CMAKE_BUILD_TYPE": "Release", "LLVM_ENABLE_RTTI": "OFF"},
    }

    def test_host_overrides_common_and_targets_joined(self) -> None:
        entry = {"cmake": {"LLVM_ENABLE_RTTI": "ON", "CMAKE_C_COMPILER": "{bootstrap}/bin/clang"}}
        out = build_llvm.cmake_definitions(self.RECIPE, entry, Path("/w/boot"))
        self.assertIn("-DLLVM_ENABLE_RTTI=ON", out)
        self.assertNotIn("-DLLVM_ENABLE_RTTI=OFF", out)
        self.assertIn("-DCMAKE_C_COMPILER=/w/boot/bin/clang", out)
        self.assertIn("-DLLVM_TARGETS_TO_BUILD=X86;AArch64", out)
        self.assertEqual(len(out), len(set(out)))

    def test_bootstrap_path_is_posix(self) -> None:
        # cmake يقرأ \ هروبًا، فالمسارُ بشرطاتٍ أماميّة على Windows أيضًا.
        entry = {"cmake": {"CMAKE_AR": "{bootstrap}/bin/llvm-lib.exe"}}
        out = build_llvm.cmake_definitions(self.RECIPE, entry, Path("w") / "boot")
        self.assertIn("-DCMAKE_AR=w/boot/bin/llvm-lib.exe", out)
        self.assertFalse(any("\\" in d for d in out), out)

    def test_placeholder_without_bootstrap_fails(self) -> None:
        stack, err = quiet()
        with stack, self.assertRaises(SystemExit):
            build_llvm.cmake_definitions(self.RECIPE, {"cmake": {"X": "{bootstrap}/bin/clang"}}, None)
        self.assertIn("{bootstrap}", err.getvalue())

    def test_no_placeholder_without_bootstrap(self) -> None:
        out = build_llvm.cmake_definitions(self.RECIPE, {}, None)
        self.assertIn("-DCMAKE_BUILD_TYPE=Release", out)


class Recipe(unittest.TestCase):
    # الوصفةُ الحقيقيّة: ما يقرؤه السكربتُ بـ[] يُفحص هنا، لا بعد ساعتين على جهاز التكامل المستمرّ.
    @classmethod
    def setUpClass(cls) -> None:
        cls.recipe, _ = build_llvm.load_recipe()

    def test_schema_and_hosts(self) -> None:
        self.assertEqual(self.recipe["schema"], 1)
        self.assertEqual(set(self.recipe["host"]), set(build_llvm.HOSTS))

    def test_release_name(self) -> None:
        llvm = self.recipe["llvm"]
        self.assertEqual(build_llvm.release_name(self.recipe), f"{llvm['version']}-{llvm['revision']}")
        self.assertEqual(build_llvm.release_name({"llvm": {"version": "1.2.3", "revision": 12}}), "1.2.3-12")
        # عددٌ صحيحٌ من ١: لا نصّ، ولا True (وهو int في Python)، ولا صفر، ولا غياب.
        for bad in ({"revision": "1"}, {"revision": True}, {"revision": 0}, {"revision": 1.0}, {}):
            with self.subTest(bad=bad), mock.patch.object(build_llvm, "fail", side_effect=SystemExit(1)) as fail:
                with self.assertRaises(SystemExit):
                    build_llvm.release_name({"llvm": {"version": "1.2.3", **bad}})
                self.assertIn("revision", fail.call_args.args[0])

    def test_pinned_downloads(self) -> None:
        version = self.recipe["llvm"]["version"]
        llvm = self.recipe["llvm"]
        pairs = [(llvm["source_url"], llvm["source_sha256"])]
        pairs += [(e["bootstrap_url"], e["bootstrap_sha256"])
                  for e in self.recipe["host"].values() if "bootstrap_url" in e]
        for url, sha in pairs:
            self.assertTrue(url.startswith("https://"), url)
            self.assertTrue(url.endswith(".tar.xz"), url)
            self.assertIn(f"/llvmorg-{version}/", url)
            self.assertIn(version, url.rsplit("/", 1)[1])
            self.assertRegex(sha, SHA256, url)
        self.assertEqual(len({sha for _, sha in pairs}), len(pairs), "بصمةٌ مكرّرة")

    def test_host_keys(self) -> None:
        for host, entry in self.recipe["host"].items():
            with self.subTest(host=host):
                if host.startswith("windows-"):
                    for key in ("msvc_tools_version", "msvc_arch", "msvc_component", "windows_sdk_version"):
                        self.assertIn(key, entry)
                    self.assertIn("bootstrap_url", entry, "Windows يبني بـclang-cl من الحزمة الرسميّة")
                elif host.startswith("macos-"):
                    self.assertIn("xcode_version", entry)
                else:
                    self.assertIn("glibc_max", entry)
                    build_llvm.version_key(entry["glibc_max"])
                if "copy_from_bootstrap" in entry:
                    self.assertIn("bootstrap_url", entry)
                    for rel in entry["copy_from_bootstrap"]:
                        keep = build_llvm.keep_bootstrap_for(host)
                        self.assertTrue(keep(rel) or keep(rel + "/x"),
                                        f"{rel} يُنسخ من الحزمة الرسميّة ولا يُفكّ منها")
                for key, value in {**self.recipe["cmake"], **entry.get("cmake", {})}.items():
                    self.assertIsInstance(value, str, key)

    def test_definitions_for_every_host(self) -> None:
        for host, entry in self.recipe["host"].items():
            with self.subTest(host=host):
                bootstrap = Path("/b") if "bootstrap_url" in entry else None
                out = build_llvm.cmake_definitions(self.recipe, entry, bootstrap)
                self.assertFalse([d for d in out if "{" in d], out)
                keys = [d.split("=", 1)[0] for d in out]
                self.assertEqual(len(keys), len(set(keys)))

    def test_glibc_hosts_skip_exegesis(self) -> None:
        # llvm-exegesis المبنيّةُ على Ubuntu 22.04 تطلب glibc 2.35، فوق glibc_max، فرفض verify الحزمةَ بعد ساعات
        # البناء على لينكس كلّها (التشغيل 46167552081). فمن حذف التعريفَ أو أعاده منصّةٌ عرف هنا لا هناك.
        for host, entry in self.recipe["host"].items():
            if "glibc_max" in entry:
                with self.subTest(host=host):
                    self.assertIn("-DLLVM_TOOL_LLVM_EXEGESIS_BUILD=OFF",
                                  build_llvm.cmake_definitions(self.recipe, entry, Path("/b")))

    def test_macos_x64_builds_only_shipped_clang_tools(self) -> None:
        # من clang/tools يُبنى على macOS بمعالج Intel ما تنسخه المنصّاتُ الأخرى من الحزمة الرسميّة وحده، وأثقلُ ما
        # يُطفأ libclang وlibclang-cpp. وكان تشغيلُ 46167552081 قد بلغ ساعتين وربعًا ولم ينتهِ.
        values = {**self.recipe["cmake"], **self.recipe["host"]["macos-x64"]["cmake"]}
        off = {k for k, v in values.items() if k.startswith("CLANG_TOOL_") and v == "OFF"}
        self.assertTrue({"CLANG_TOOL_LIBCLANG_BUILD", "CLANG_TOOL_CLANG_SHLIB_BUILD"} <= off, off)
        for kept in ("DRIVER", "CLANG_FORMAT", "EXTRA"):
            self.assertNotIn(f"CLANG_TOOL_{kept}_BUILD", values)
        # وbuiltins يبنيها مشروعُ builtins وحده: المفتاحُ يمرّ إلى ضبط runtimes فتُبنى مرّتين.
        self.assertNotIn("COMPILER_RT_BUILD_BUILTINS", values)
        self.assertIn("lib/clang/23/lib/darwin/libclang_rt.osx.a", self.recipe["host"]["macos-x64"]["sanitizer_runtimes"])

    def test_undeclared_toggles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "CMakeCache.txt"
            cache.write_bytes(b"# comment\nA_TOOL_X_BUILD:BOOL=OFF\nA_TOOL_Y_BUILD:UNINITIALIZED=OFF\n"
                              b"LLVM_ENABLE_LTO:UNINITIALIZED=OFF\n")
            got = build_llvm.undeclared_toggles(cache, ["-DA_TOOL_X_BUILD=OFF", "-DA_TOOL_Y_BUILD=OFF",
                                                        "-DA_TOOL_Z_BUILD=OFF", "-DLLVM_ENABLE_LTO=OFF",
                                                        "-DB_TOOL_W_BUILD=ON", "-DA_TOOL_X_BUILD:BOOL=OFF"])
        # المعلَنُ يمرّ، وما ليس مفتاحَ أداةٍ لا يُسأل عنه، وما لم يُكتب في الذاكرة أصلًا كغير المعلَن،
        # ويُسأل عن المفتاح أيًّا كانت قيمتُه. والمكتوبُ بنوعه يُرفض: CMake يسجّله BOOL وإن لم يعلنه المشروع.
        self.assertEqual(got, ["A_TOOL_X_BUILD", "A_TOOL_Y_BUILD", "A_TOOL_Z_BUILD", "B_TOOL_W_BUILD"])

    def test_packages(self) -> None:
        # النشرُ للمنصّات الستّ معًا أو لا نشر، فمنصّةٌ ناقصةٌ في [package] تقول لصاحبها «لم تُنشر» كذبًا.
        self.assertIn(set(self.recipe.get("package", {})), (set(), set(build_llvm.HOSTS)))
        # بصمةٌ منسوخةٌ لمنصّتين: لا تطابق حزمةُ إحداهما.
        values = list(self.recipe.get("package", {}).values())
        self.assertEqual(len(set(values)), len(values))
        for host, sha in self.recipe.get("package", {}).items():
            self.assertIn(host, build_llvm.HOSTS)
            self.assertRegex(sha, SHA256, host)

    def test_package_section_is_last(self) -> None:
        # recipe_digest يقطع عند [package]: فإن جاء بعده جدولٌ خرج من البصمة بصمت.
        _, raw = build_llvm.load_recipe()
        self.assertNotIn(b"\r", raw)
        self.assertEqual(raw.count(b"\n[package]"), 1)
        tail = raw.partition(b"\n[package]")[2]
        import tomllib
        self.assertEqual(set(tomllib.loads("[package]" + tail.decode("utf-8"))), {"package"})

    def test_sanitizer_runtimes_claimed(self) -> None:
        # ASan على كلّ المنصّات إلّا Windows ARM (ق‑٧ §٥)، ويتحقّق منه السكربت. والمسارُ بالرقم الرئيسيّ.
        major = self.recipe["llvm"]["version"].split(".")[0]
        for host, entry in self.recipe["host"].items():
            with self.subTest(host=host):
                runtimes = entry.get("sanitizer_runtimes", [])
                if host == "windows-arm64":
                    self.assertEqual(runtimes, [])
                    continue
                self.assertTrue(any("asan" in r for r in runtimes), runtimes)
                for rel in runtimes:
                    self.assertTrue(rel.startswith(f"lib/clang/{major}/lib/"), rel)
                    if "bootstrap_url" in entry:
                        # تأتي مع lib/clang من الحزمة الرسميّة، فيُتحقَّق منها بعد فكّها.
                        self.assertIn("lib/clang", entry["copy_from_bootstrap"])

    def test_dry_run_every_host(self) -> None:
        # السكربتُ نفسُه بوسائطه، كما يشغّله llvm.yml، بلا بناء.
        with tempfile.TemporaryDirectory(prefix="sad_llvm_") as work:
            for host in build_llvm.HOSTS:
                with self.subTest(host=host):
                    result = subprocess.run(
                        [sys.executable, str(HERE / "build_llvm.py"), "--host", host, "--work", work, "--dry-run"],
                        capture_output=True, text=True, encoding="utf-8",
                        env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"},
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    lines = result.stdout.splitlines()
                    self.assertEqual(lines[:3], ["cmake", "-G", "Ninja"])
                    self.assertTrue(any(line.startswith("-DCMAKE_INSTALL_PREFIX=") for line in lines))
                    if host.startswith("linux-"):
                        # كما في test_glibc_hosts_skip_exegesis، لكن في الأمر الذي يُشغَّل فعلًا.
                        self.assertIn("-DLLVM_TOOL_LLVM_EXEGESIS_BUILD=OFF", lines)
            self.assertEqual(os.listdir(work), [], "--dry-run كتب في مجلّد العمل")


class Versions(unittest.TestCase):
    def test_numeric_not_lexicographic(self) -> None:
        key = build_llvm.version_key
        self.assertLess(key("2.4"), key("2.34"))
        self.assertLess(key("2.34"), key("2.35"))
        self.assertEqual(key("2.34"), key("2.34"))
        self.assertLess(key("2.34"), key("2.34.1"))


class Glibc(Temp):
    def elf(self, rel: str, *versions: bytes) -> Path:
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x7fELF\x02\x01\x01" + b"\x00" * 9 + b"\x00".join(versions) + b"\x00tail")
        return path

    def test_highest_version_in_elf_files(self) -> None:
        self.elf("bin/clang", b"GLIBC_2.17", b"GLIBC_2.34", b"GLIBC_2.3.4", b"GLIBC_PRIVATE")
        self.elf("lib/x/libc++.so", b"GLIBC_2.28")
        self.assertEqual(build_llvm.glibc_needed(self.tmp), "2.34")

    def test_patch_version_and_non_elf(self) -> None:
        self.elf("bin/a", b"GLIBC_2.3.4", b"GLIBC_2.2.5")
        # ليس ELF: نصٌّ يذكر إصدارًا أحدث لا يُحسب.
        (self.tmp / "README").write_bytes(b"GLIBC_2.99\x00")
        self.assertEqual(build_llvm.glibc_needed(self.tmp), "2.3.4")

    def test_version_needs_terminator(self) -> None:
        # GLIBC_2.340 ليس GLIBC_2.34، وبلا صفرٍ بعده لا يُعدّ اسمَ إصدار.
        self.elf("bin/a", b"GLIBC_2.17", b"GLIBC_2.35x")
        self.assertEqual(build_llvm.glibc_needed(self.tmp), "2.17")

    def test_symlink_not_followed(self) -> None:
        if not can_symlink(self.tmp):
            self.skipTest("لا روابطَ رمزيّةً هنا")
        outside = Path(tempfile.mkdtemp(prefix="sad_llvm_out_"))
        try:
            (outside / "elf").write_bytes(b"\x7fELF" + b"GLIBC_2.99\x00")
            (self.tmp / "bin").mkdir()
            os.symlink(outside / "elf", self.tmp / "bin" / "link")
            self.elf("bin/real", b"GLIBC_2.17")
            self.assertEqual(build_llvm.glibc_needed(self.tmp), "2.17")
        finally:
            (outside / "elf").unlink()
            outside.rmdir()

    def test_empty_tree(self) -> None:
        self.assertEqual(build_llvm.glibc_needed(self.tmp), "2.0")


class Stamp(Temp):
    def test_exact_bytes(self) -> None:
        raw = b"schema = 1\n"
        build_llvm.write_stamp(self.tmp, "linux-x64", raw, {"z": "1", "glibc_needed": "2.34"})
        want = (f'host = "linux-x64"\nrecipe_sha256 = "{hashlib.sha256(raw).hexdigest()}"\n'
                'glibc_needed = "2.34"\nz = "1"\n')
        data = (self.tmp / build_llvm.STAMP).read_bytes()
        self.assertEqual(data, want.encode("utf-8"))
        self.assertNotIn(b"\r", data)


class PackageRoundTrip(Temp):
    NAME = "sad-llvm-0.0.1-linux-x64"

    def install(self, links: bool) -> Path:
        root = self.tmp / "install"
        (root / "bin").mkdir(parents=True)
        (root / "lib" / "clang" / "0").mkdir(parents=True)
        (root / "bin" / "clang-0").write_bytes(b"\x7fELF clang")
        (root / "lib" / "clang" / "0" / "stddef.h").write_bytes("// ترويسة\n".encode("utf-8"))
        (root / build_llvm.STAMP).write_bytes(b'host = "linux-x64"\n')
        if links:
            os.symlink("clang-0", root / "bin" / "clang")
        return root

    def test_package_extract(self) -> None:
        links = can_symlink(self.tmp)
        install = self.install(links)
        out = self.tmp / "dist"
        build_llvm.package(install, self.NAME, out)
        archive = out / f"{self.NAME}.tar.xz"
        # صيغةُ sha256sum بمسافتين، ويقرؤها sha256sum --check في llvm.yml.
        line = (out / f"{archive.name}.sha256").read_bytes()
        self.assertEqual(line, f"{build_llvm.sha256_of(archive)}  {archive.name}\n".encode("ascii"))
        self.assertEqual(sorted(p.name for p in out.iterdir()), [archive.name, archive.name + ".sha256"])

        with tarfile.open(archive) as tar:
            names = tar.getnames()
        self.assertTrue(all(n == self.NAME or n.startswith(self.NAME + "/") for n in names), names)

        dest = self.tmp / "dest"
        dest.mkdir()
        root = build_llvm.extract(archive, dest, lambda rel: True)
        self.assertEqual(root, dest / self.NAME)
        self.assertEqual(sorted(p.name for p in dest.iterdir()), [self.NAME], "بقي مجلّدٌ مؤقّت")
        for rel in ("bin/clang-0", "lib/clang/0/stddef.h", build_llvm.STAMP):
            self.assertEqual((root / rel).read_bytes(), (install / rel).read_bytes(), rel)
        if links:
            link = root / "bin" / "clang"
            self.assertTrue(link.is_symlink(), "الرابطُ صار ملفًّا")
            self.assertEqual(os.readlink(link), "clang-0")

        # لا يُفكّ ثانيةً إن وُجد.
        (root / "marker").write_bytes(b"")
        self.assertEqual(build_llvm.extract(archive, dest, lambda rel: True), root)
        self.assertTrue((root / "marker").exists())

    def test_owner_normalized_with_and_without_xz(self) -> None:
        install = self.install(False)
        for xz in (False, True):
            with self.subTest(xz=xz):
                out = self.tmp / f"dist-{xz}"
                which = build_llvm.shutil.which if xz else (lambda tool, **kw: None)
                if xz and not build_llvm.shutil.which("xz"):
                    self.skipTest("لا xz هنا")
                with mock.patch.object(build_llvm.shutil, "which", side_effect=which):
                    build_llvm.package(install, self.NAME, out)
                with tarfile.open(out / f"{self.NAME}.tar.xz") as tar:
                    members = tar.getmembers()
                self.assertTrue(members)
                self.assertTrue(all((m.uid, m.gid, m.uname, m.gname) == (0, 0, "", "") for m in members))

    def watchdog(self) -> None:
        # إن انتظر الحزمُ xz لا يُغلق دخلُه، فشل الاختبارُ بعد دقيقتين بتتبّعه، لا بعد مهلة الجهاز كلّها.
        faulthandler.dump_traceback_later(120, exit=True, file=sys.__stderr__)
        self.addCleanup(faulthandler.cancel_dump_traceback_later)

    def test_xz_failure_fails(self) -> None:
        # xz يخرج بخطأ: لا تُترك حزمةٌ مقطوعةٌ تُحسب بصمتُها فتمرّ.
        self.watchdog()
        install = self.install(False)
        failing = [sys.executable, "-c", "import sys; sys.stdin.buffer.read(); sys.exit(3)"]
        real = subprocess.Popen
        with mock.patch.object(build_llvm.shutil, "which", return_value="xz"), \
             mock.patch.object(build_llvm.subprocess, "Popen",
                               side_effect=lambda command, **kw: real(failing, **kw)):
            self.fails(build_llvm.package, install, self.NAME, self.tmp / "dist", want="xz")
        self.assertFalse((self.tmp / "dist" / f"{self.NAME}.tar.xz.sha256").exists())

    def test_xz_exits_early_fails(self) -> None:
        # xz يخرج قبل أن يقرأ: الأنبوبُ ينكسر، ويُقال رمزُ خروجه لا BrokenPipeError.
        self.watchdog()
        install = self.install(False)
        (install / "big").write_bytes(os.urandom(1 << 22))
        failing = [sys.executable, "-c", "import sys; sys.exit(4)"]
        real = subprocess.Popen
        with mock.patch.object(build_llvm.shutil, "which", return_value="xz"), \
             mock.patch.object(build_llvm.subprocess, "Popen",
                               side_effect=lambda command, **kw: real(failing, **kw)):
            self.fails(build_llvm.package, install, self.NAME, self.tmp / "dist", want="رمز الخروج 4")

    def test_extract_filters_and_replaces_partial(self) -> None:
        build_llvm.package(self.install(False), self.NAME, self.tmp / "dist")
        archive = self.tmp / "dist" / f"{self.NAME}.tar.xz"
        dest = self.tmp / "dest"
        stale = dest / f"{self.NAME}.partial" / self.NAME / "bin"
        stale.mkdir(parents=True)
        (stale / "half-written").write_bytes(b"x")
        root = build_llvm.extract(archive, dest, lambda rel: rel.startswith("lib/"))
        self.assertTrue((root / "lib" / "clang" / "0" / "stddef.h").is_file())
        self.assertFalse((root / "bin").exists())
        self.assertFalse((root / build_llvm.STAMP).exists())
        self.assertEqual(sorted(p.name for p in dest.iterdir()), [self.NAME])

    def test_extract_ignores_other_roots(self) -> None:
        # ما ليس تحت مجلّد الأرشيف لا يُفكّ: لا يكتب أرشيفٌ خارجَ مجلّده.
        archive = self.tmp / "pkg-1.tar.xz"
        with tarfile.open(archive, "w:xz") as tar:
            for name, data in (("pkg-1/ok", b"1"), ("other/evil", b"2")):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        dest = self.tmp / "dest"
        dest.mkdir()
        root = build_llvm.extract(archive, dest, lambda rel: True)
        self.assertEqual((root / "ok").read_bytes(), b"1")
        self.assertEqual(sorted(p.name for p in dest.iterdir()), ["pkg-1"])


class CopyFromBootstrap(Temp):
    def test_file_dir_link_and_missing(self) -> None:
        boot, install = self.tmp / "boot", self.tmp / "install"
        (boot / "bin").mkdir(parents=True)
        (boot / "lib" / "clang" / "0").mkdir(parents=True)
        (boot / "bin" / "clang-0").write_bytes(b"clang")
        (boot / "lib" / "clang" / "0" / "x.h").write_bytes(b"h")
        links = can_symlink(self.tmp)
        wanted = ["bin/clang-0", "lib/clang"]
        if links:
            os.symlink("clang-0", boot / "bin" / "clang")
            wanted.append("bin/clang")
        install.mkdir()
        build_llvm.copy_from_bootstrap({"copy_from_bootstrap": wanted}, boot, install)
        # مرّتين: الثانيةُ تكتب فوق الأولى ولا تفشل.
        build_llvm.copy_from_bootstrap({"copy_from_bootstrap": wanted}, boot, install)
        self.assertEqual((install / "bin" / "clang-0").read_bytes(), b"clang")
        self.assertEqual((install / "lib" / "clang" / "0" / "x.h").read_bytes(), b"h")
        if links:
            self.assertTrue((install / "bin" / "clang").is_symlink())
            self.assertEqual(os.readlink(install / "bin" / "clang"), "clang-0")
        self.fails(build_llvm.copy_from_bootstrap, {"copy_from_bootstrap": ["bin/nope"]}, boot, install,
                   want="bin/nope")


class Server(ThreadingHTTPServer):
    body = b""
    ranges = True
    # أعطالٌ تقع مرّةً ثمّ يجيب الخادمُ سليمًا: truncate (ينقطع في منتصف الجسم)، bad_range (206 من غير موضعه).
    faults: list
    requests: list


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        server = self.server
        wanted = self.headers.get("Range")
        server.requests.append((self.path, wanted, self.headers.get("User-Agent")))
        if self.path == "/redirect/pkg.tar.xz":
            # كما في إصدارات GitHub: الرابطُ يحوّل إلى خادم الملفّات.
            self.send_response(302)
            self.send_header("Location", "/files/pkg.tar.xz")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path != "/files/pkg.tar.xz":
            self.send_error(404)
            return
        fault = server.faults.pop(0) if server.faults else None
        body, status, start = server.body, 200, 0
        if wanted and server.ranges:
            start = int(wanted.removeprefix("bytes=").removesuffix("-"))
            if start >= len(body):
                self.send_error(416)
                return
            status, body = 206, body[start:]
        if fault == "bad_range" and status == 206:
            start, body = 0, server.body
        self.send_response(status)
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{len(server.body) - 1}/{len(server.body)}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if fault == "truncate":
            self.wfile.write(body[: len(body) // 2])
            self.wfile.flush()
            self.close_connection = True
            return
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


class Fetch(Temp):
    BODY = bytes(range(256)) * 4096

    def setUp(self) -> None:
        super().setUp()
        # لا وكيلَ لخادمٍ محلّيّ، وإن كان في البيئة وكيل.
        self.stack.enter_context(mock.patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*"}))
        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.body, self.server.requests, self.server.faults = self.BODY, [], []
        # لا انتظارَ بين المحاولات في الاختبار.
        self.sleep = self.stack.enter_context(mock.patch.object(build_llvm.time, "sleep"))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/files/pkg.tar.xz"
        self.sha = hashlib.sha256(self.BODY).hexdigest()
        self.dl = self.tmp / "dl"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def test_fresh(self) -> None:
        dest = build_llvm.fetch(self.url, self.sha, self.dl)
        self.assertEqual(dest, self.dl / "pkg.tar.xz")
        self.assertEqual(dest.read_bytes(), self.BODY)
        self.assertEqual(self.server.requests, [("/files/pkg.tar.xz", None, build_llvm.USER_AGENT)])
        self.assertEqual(sorted(p.name for p in self.dl.iterdir()), ["pkg.tar.xz"])

    def test_resume(self) -> None:
        self.dl.mkdir()
        half = len(self.BODY) // 3
        (self.dl / "pkg.tar.xz.part").write_bytes(self.BODY[:half])
        dest = build_llvm.fetch(self.url, self.sha, self.dl)
        self.assertEqual(dest.read_bytes(), self.BODY)
        self.assertEqual([r[1] for r in self.server.requests], [f"bytes={half}-"])
        self.assertFalse((self.dl / "pkg.tar.xz.part").exists())

    def test_server_ignores_range(self) -> None:
        # خادمٌ لا يستأنف يعيد الملفَّ كلَّه (200)، فيُكتب من الصفر لا فوق الجزء.
        self.server.ranges = False
        self.dl.mkdir()
        (self.dl / "pkg.tar.xz.part").write_bytes(b"garbage")
        dest = build_llvm.fetch(self.url, self.sha, self.dl)
        self.assertEqual(dest.read_bytes(), self.BODY)

    def test_existing_file_not_downloaded_but_checked(self) -> None:
        self.dl.mkdir()
        (self.dl / "pkg.tar.xz").write_bytes(self.BODY)
        build_llvm.fetch(self.url, self.sha, self.dl)
        self.assertEqual(self.server.requests, [])
        (self.dl / "pkg.tar.xz").write_bytes(self.BODY[:-1])
        self.fails(build_llvm.fetch, self.url, self.sha, self.dl, want="pkg.tar.xz")

    def test_wrong_sha(self) -> None:
        self.fails(build_llvm.fetch, self.url, "0" * 64, self.dl, want="0" * 64)
        # حُذف، فلا يعلق التشغيلُ التالي على ملفٍّ فاسد.
        self.assertFalse((self.dl / "pkg.tar.xz").exists())

    def test_not_found_retries_then_fails(self) -> None:
        self.fails(build_llvm.fetch, self.url.replace("pkg", "nope"), self.sha, self.dl, want="nope")
        self.assertEqual(len(self.server.requests), 5)
        self.assertEqual(self.sleep.call_count, 4)

    def test_timeout_set(self) -> None:
        # بلا مهلة يعلّق اتّصالٌ متوقّفٌ العملَ إلى حدّه.
        real = build_llvm.urllib.request.urlopen
        seen = []
        with mock.patch.object(build_llvm.urllib.request, "urlopen",
                               side_effect=lambda req, **kw: seen.append(kw) or real(req, **kw)):
            build_llvm.fetch(self.url, self.sha, self.dl)
        self.assertEqual([kw.get("timeout") for kw in seen], [60])

    def test_truncated_body_resumes(self) -> None:
        # الخادمُ يغلق قبل Content-Length: يُعدّ انقطاعًا، ويُستأنف من حيث وقف.
        self.server.faults = ["truncate"]
        dest = build_llvm.fetch(self.url, self.sha, self.dl)
        self.assertEqual(dest.read_bytes(), self.BODY)
        ranges = [r[1] for r in self.server.requests]
        self.assertEqual(ranges[0], None)
        self.assertEqual(ranges[1:], [f"bytes={len(self.BODY) // 2}-"])

    def test_wrong_content_range_retried(self) -> None:
        # 206 لا يبدأ من الموضع المطلوب: لا يُلصق بالجزء، بل تُعاد المحاولة.
        self.dl.mkdir()
        half = len(self.BODY) // 3
        (self.dl / "pkg.tar.xz.part").write_bytes(self.BODY[:half])
        self.server.faults = ["bad_range"]
        dest = build_llvm.fetch(self.url, self.sha, self.dl)
        self.assertEqual(dest.read_bytes(), self.BODY)
        self.assertEqual(len(self.server.requests), 2)

    def test_complete_part_416(self) -> None:
        # الجزءُ المنزَّل هو الملفُّ كلُّه: يجيب الخادمُ 416، فيُقبل وتحكم البصمة.
        self.dl.mkdir()
        (self.dl / "pkg.tar.xz.part").write_bytes(self.BODY)
        dest = build_llvm.fetch(self.url, self.sha, self.dl)
        self.assertEqual(dest.read_bytes(), self.BODY)
        self.assertEqual([r[1] for r in self.server.requests], [f"bytes={len(self.BODY)}-"])

    def test_redirect_keeps_range(self) -> None:
        self.dl.mkdir()
        half = len(self.BODY) // 2
        (self.dl / "pkg.tar.xz.part").write_bytes(self.BODY[:half])
        dest = build_llvm.fetch(self.url.replace("/files/", "/redirect/"), self.sha, self.dl)
        self.assertEqual(dest.read_bytes(), self.BODY)
        self.assertEqual([(r[0], r[1]) for r in self.server.requests],
                         [("/redirect/pkg.tar.xz", f"bytes={half}-"), ("/files/pkg.tar.xz", f"bytes={half}-")])


class Host(unittest.TestCase):
    # المعالجُ الحقيقيّ مستبدَلٌ بما يقوله platform، فلا يتعلّق الاختبارُ بجهازه. ويُختبر native_machine وحده أدناه.
    def detect(self, system: str, machine: str) -> str:
        with mock.patch.object(fetch_llvm.platform, "system", return_value=system), \
             mock.patch.object(fetch_llvm.platform, "machine", return_value=machine), \
             mock.patch.object(fetch_llvm, "native_machine", side_effect=lambda s, m: m):
            return fetch_llvm.this_host()

    def test_rosetta_is_arm64(self) -> None:
        # Python بمعالج x64 تحت Rosetta: sysctl.proc_translated يساوي 1، فالجهازُ ARM.
        done = subprocess.CompletedProcess([], 0, stdout="1\n", stderr="")
        with mock.patch.object(fetch_llvm.subprocess, "run", return_value=done):
            self.assertEqual(fetch_llvm.native_machine("Darwin", "x86_64"), "arm64")

    def test_native_intel_mac(self) -> None:
        done = subprocess.CompletedProcess([], 0, stdout="0\n", stderr="")
        with mock.patch.object(fetch_llvm.subprocess, "run", return_value=done):
            self.assertEqual(fetch_llvm.native_machine("Darwin", "x86_64"), "x86_64")

    def test_other_systems_unchanged(self) -> None:
        self.assertEqual(fetch_llvm.native_machine("Linux", "aarch64"), "aarch64")
        self.assertEqual(fetch_llvm.native_machine("Darwin", "arm64"), "arm64")

    @unittest.skipUnless(sys.platform == "win32", "IsWow64Process2 على Windows وحده")
    def test_windows_native_matches_os(self) -> None:
        # على جهاز الاختبار نفسِه: المعالجُ الذي يعيده النظام هو معالجُ Windows.
        native = fetch_llvm.native_machine("Windows", "amd64")
        self.assertIn(native, ("arm64", "amd64"))
        # Python بمعالج ARM أصليٌّ لا محالة. أمّا AMD64 فقد يكون محاكًى على ARM، فيصحّ فيه الجوابان.
        # وعلى جهاز ARM في التكامل المستمرّ يجب أن يقول arm64، وإن كان Python محاكًى: هذا ما كُتب الكودُ له.
        if fetch_llvm.platform.machine().upper() == "ARM64" or os.environ.get("RUNNER_ARCH") == "ARM64":
            self.assertEqual(native, "arm64")
        elif os.environ.get("RUNNER_ARCH") == "X64":
            self.assertEqual(native, "amd64")

    def test_known(self) -> None:
        cases = {
            ("Windows", "AMD64"): "windows-x64",
            ("Windows", "ARM64"): "windows-arm64",
            ("Linux", "x86_64"): "linux-x64",
            ("Linux", "aarch64"): "linux-arm64",
            ("Darwin", "x86_64"): "macos-x64",
            ("Darwin", "arm64"): "macos-arm64",
        }
        for (system, machine), host in cases.items():
            with self.subTest(system=system, machine=machine):
                self.assertEqual(self.detect(system, machine), host)
                self.assertIn(host, build_llvm.HOSTS)

    def test_unknown(self) -> None:
        for system, machine in (("FreeBSD", "amd64"), ("Linux", "riscv64"), ("Linux", "armv7l")):
            stack, err = quiet()
            with self.subTest(system=system, machine=machine), stack, self.assertRaises(SystemExit):
                self.detect(system, machine)


class FetchOffline(Temp):
    # fetch_llvm.py --archive: الحزمةُ المنشورة تُتحقَّق ببصمة [package] وتُفكّ، بلا إنترنت.
    def setUp(self) -> None:
        super().setUp()
        recipe, raw = build_llvm.load_recipe()
        self.name = f"sad-llvm-{build_llvm.release_name(recipe)}-linux-x64"
        install = self.tmp / "install"
        (install / "bin").mkdir(parents=True)
        (install / "bin" / "llvm-config").write_bytes(b"x")
        build_llvm.package(install, self.name, self.tmp / "dist")
        self.archive = self.tmp / "dist" / f"{self.name}.tar.xz"
        self.recipe = {**recipe, "package": {"linux-x64": build_llvm.sha256_of(self.archive)}}
        self.raw = raw
        self.stack.enter_context(mock.patch.object(fetch_llvm.recipe_tools, "load_recipe",
                                                   side_effect=lambda: (self.recipe, self.raw)))
        self.stack.enter_context(mock.patch.object(sys.stdout, "reconfigure", create=True))
        self.stack.enter_context(mock.patch.object(sys.stderr, "reconfigure", create=True))

    def main(self, *args: str) -> None:
        with mock.patch.object(sys, "argv", ["fetch_llvm.py", *args]):
            fetch_llvm.main()

    def test_extracts_matching_archive(self) -> None:
        dest = self.tmp / "dest"
        self.main("--dest", str(dest), "--host", "linux-x64", "--archive", str(self.archive))
        self.assertEqual((dest / self.name / "bin" / "llvm-config").read_bytes(), b"x")
        # مرّةً ثانيةً يرفض: لا يكتب فوق حزمةٍ مفكوكة.
        self.fails(self.main, "--dest", str(dest), "--host", "linux-x64", "--archive", str(self.archive))

    def test_verify_after_extract(self) -> None:
        # --verify: فحوصُ البناء على المفكوك، بوصفة منصّته هو. وبلاه لا تُشغَّل.
        name = self.name.replace("linux-x64", "macos-arm64")
        install = self.tmp / "install-mac"
        (install / "bin").mkdir(parents=True)
        (install / "bin" / "llvm-config").write_bytes(b"x")
        build_llvm.package(install, name, self.tmp / "dist")
        archive = self.tmp / "dist" / f"{name}.tar.xz"
        self.recipe["package"]["macos-arm64"] = build_llvm.sha256_of(archive)
        dest = self.tmp / "dest"
        with mock.patch.object(fetch_llvm.recipe_tools, "verify") as verify:
            self.main("--dest", str(dest), "--host", "macos-arm64", "--archive", str(archive), "--verify")
            self.assertEqual(verify.call_args.args, (self.recipe, self.recipe["host"]["macos-arm64"], dest / name))
            self.main("--dest", str(self.tmp / "other"), "--host", "macos-arm64", "--archive", str(archive))
            self.assertEqual(verify.call_count, 1)

    def test_rejects_wrong_archive(self) -> None:
        self.recipe["package"]["linux-x64"] = "0" * 64
        self.fails(self.main, "--dest", str(self.tmp / "dest"), "--host", "linux-x64",
                   "--archive", str(self.archive), want="0" * 64)
        self.assertFalse((self.tmp / "dest" / self.name).exists())

    def test_renamed_archive(self) -> None:
        # ملفٌّ نُقل بلا إنترنت وأُعيدت تسميتُه: يُفكّ في مجلّدٍ باسم الحزمة المنشور.
        renamed = self.tmp / "llvm.tar.xz"
        renamed.write_bytes(self.archive.read_bytes())
        dest = self.tmp / "dest"
        self.main("--dest", str(dest), "--host", "linux-x64", "--archive", str(renamed))
        self.assertEqual((dest / self.name / "bin" / "llvm-config").read_bytes(), b"x")

    def test_unpublished_host(self) -> None:
        self.fails(self.main, "--dest", str(self.tmp / "dest"), "--host", "macos-x64",
                   "--archive", str(self.archive), want="macos-x64")

    def test_long_path_on_windows(self) -> None:
        # مسارٌ تجاوز حدَّ Windows: رسالةٌ بمجلّدٍ قصيرٍ والحزمةِ المنزَّلة، لا خطأُ Python بالإنجليزيّة.
        long = "C:\\" + "a\\" * 140 + "x.h"
        dest = self.tmp / "dest"
        (dest / f"{self.name}.partial").mkdir(parents=True)
        with mock.patch.object(fetch_llvm, "IS_WINDOWS", True), \
             mock.patch.object(fetch_llvm, "long_paths_enabled", return_value=False), \
             mock.patch.object(fetch_llvm.recipe_tools, "extract", side_effect=FileNotFoundError(2, "x", long)):
            self.fails(self.main, "--dest", str(dest), "--host", "linux-x64", "--archive", str(self.archive),
                       want=f"--archive {os.path.abspath(self.archive)}")
            self.assertFalse((dest / f"{self.name}.partial").exists())
            # وفي طريق التنزيل، طريقِ المتطوّع: الحزمةُ التي نزّلها السكربت.
            with mock.patch.object(fetch_llvm.recipe_tools, "fetch", return_value=self.archive):
                self.fails(self.main, "--dest", str(dest), "--host", "linux-x64", want=f"--archive {self.archive}")
            # وامتلاءُ القرص في مسارٍ عميقٍ ليس طولًا.
            with mock.patch.object(fetch_llvm.recipe_tools, "extract", side_effect=OSError(28, "x", long)):
                with self.assertRaises(OSError):
                    self.main("--dest", str(dest), "--host", "linux-x64", "--archive", str(self.archive))
            # ومجلّدٌ بين ٢٤٨ و٢٥٩: Windows يقف عنده قبل الملفّ.
            with mock.patch.object(fetch_llvm.recipe_tools, "extract",
                                   side_effect=FileNotFoundError(2, "x", "C:\\" + "a" * 250)):
                self.fails(self.main, "--dest", str(dest), "--host", "linux-x64", "--archive", str(self.archive),
                           want="--archive")
            # وغيرُه يمرّ كما هو: مسارٌ قصير، أو المساراتُ الطويلة مفعّلة.
            with mock.patch.object(fetch_llvm.recipe_tools, "extract", side_effect=FileNotFoundError(2, "x", "C:\\a")):
                with self.assertRaises(FileNotFoundError):
                    self.main("--dest", str(dest), "--host", "linux-x64", "--archive", str(self.archive))
            with mock.patch.object(fetch_llvm, "long_paths_enabled", return_value=True):
                with self.assertRaises(FileNotFoundError):
                    self.main("--dest", str(dest), "--host", "linux-x64", "--archive", str(self.archive))

    def test_long_download_path_before_download(self) -> None:
        # مسارُ التنزيل نفسُه يتجاوز الحدّ: يُقال قبل التنزيل، ولا يُنزَّل شيء.
        dest = self.tmp / ("d" * 220)
        with mock.patch.object(fetch_llvm, "IS_WINDOWS", True), \
             mock.patch.object(fetch_llvm, "long_paths_enabled", return_value=False), \
             mock.patch.object(fetch_llvm.recipe_tools, "fetch") as fetch:
            self.fails(self.main, "--dest", str(dest), "--host", "linux-x64", want="--dest C:\\llvm")
            self.assertFalse(fetch.called)
            # والمساراتُ الطويلة مفعّلةً يُنزَّل.
            fetch.side_effect = RuntimeError("stop")
            with mock.patch.object(fetch_llvm, "long_paths_enabled", return_value=True):
                with self.assertRaises(RuntimeError):
                    self.main("--dest", str(dest), "--host", "linux-x64")

    def test_long_paths_enabled_reads_registry(self) -> None:
        opened = []

        class Key:
            def __init__(self, value):
                self.value = value

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def fake(value):
            def open_key(root, path):
                opened.append((root, path))
                if isinstance(value, Exception):
                    raise value
                return Key(value)

            def query(key, name):
                self.assertEqual(name, "LongPathsEnabled")
                return key.value, 4
            return types.SimpleNamespace(HKEY_LOCAL_MACHINE="HKLM", OpenKey=open_key, QueryValueEx=query)

        for value, want in ((1, True), (0, False), (FileNotFoundError(2, "x"), False)):
            with self.subTest(value=value), mock.patch.dict(sys.modules, {"winreg": fake(value)}):
                self.assertEqual(fetch_llvm.long_paths_enabled(), want)
        self.assertEqual(opened[0], ("HKLM", r"SYSTEM\CurrentControlSet\Control\FileSystem"))

    def test_path_too_long_bounds(self) -> None:
        # المجلّدُ يقف عند ٢٤٧، فما فوقه طويل، وما دونه خطأٌ آخر. وعلى غير Windows لا طولَ يُشكى منه.
        def error(length):
            return FileNotFoundError(2, "x", "C:\\" + "a" * (length - 3))

        with mock.patch.object(fetch_llvm, "long_paths_enabled", return_value=False):
            with mock.patch.object(fetch_llvm, "IS_WINDOWS", True):
                self.assertFalse(fetch_llvm.path_too_long(error(247)))
                self.assertTrue(fetch_llvm.path_too_long(error(248)))
            with mock.patch.object(fetch_llvm, "IS_WINDOWS", False):
                self.assertFalse(fetch_llvm.path_too_long(error(300)))

    def test_download_url_has_revision(self) -> None:
        # التنزيلُ من إصدار llvm-<version>-<revision>، والحزمةُ باسمه.
        self.recipe["llvm"] = {**self.recipe["llvm"], "version": "9.8.7", "revision": 4}
        with mock.patch.object(fetch_llvm.recipe_tools, "fetch", side_effect=RuntimeError("stop")) as fetch:
            with self.assertRaises(RuntimeError):
                self.main("--dest", str(self.tmp / "dest"), "--host", "linux-x64")
        self.assertEqual(fetch.call_args.args[0],
                         f"{fetch_llvm.REPO}/releases/download/llvm-9.8.7-4/sad-llvm-9.8.7-4-linux-x64.tar.xz")


class RecipeDigest(unittest.TestCase):
    # بصمةُ الوصفة في الختم لا تتغيّر حين تُكتب بصماتُ الحزم المنشورة في [package].
    def test_package_section_ignored(self) -> None:
        head = b"schema = 1\n[llvm]\nversion = \"1\"\n"
        empty = build_llvm.recipe_digest(head + b"\n[package]\n")
        filled = build_llvm.recipe_digest(head + b"\n[package]\nlinux-x64 = \"" + b"a" * 64 + b"\"\n")
        self.assertEqual(empty, filled)

    def test_recipe_change_detected(self) -> None:
        a = build_llvm.recipe_digest(b"[llvm]\nversion = \"1\"\n\n[package]\n")
        b = build_llvm.recipe_digest(b"[llvm]\nversion = \"2\"\n\n[package]\n")
        self.assertNotEqual(a, b)

    def test_ccache_in_digest(self) -> None:
        # ccache يحدّد من أين تأتي الملفّاتُ المترجَمة، فترقيتُه تعيد البناء.
        a = build_llvm.recipe_digest(b"[ccache]\nversion = \"1\"\n\n[package]\n")
        b = build_llvm.recipe_digest(b"[ccache]\nversion = \"2\"\n\n[package]\n")
        self.assertNotEqual(a, b)

    def test_real_ccache_section_in_digest(self) -> None:
        # والقسمُ في الوصفة نفسِها قبل [package]: فلو نُقل بعده خرج من البصمة بلا رسالة.
        recipe, raw = build_llvm.load_recipe()
        url = recipe["ccache"]["url"].encode()
        self.assertEqual(raw.count(url), 1)
        self.assertNotEqual(build_llvm.recipe_digest(raw), build_llvm.recipe_digest(raw.replace(url, url + b"x")))


class Deadline(unittest.TestCase):
    # المهلةُ الداخليّة توقف الأمرَ برسالة، بدل أن يقتل التكاملُ المستمرّ العمل.
    def test_expired_deadline_fails(self) -> None:
        stack, err = quiet()
        with stack, self.assertRaises(SystemExit):
            build_llvm.run([sys.executable, "-c", "import time; time.sleep(30)"], None,
                           deadline=build_llvm.time.monotonic())
        self.assertIn("--deadline-minutes", err.getvalue())

    # ويُوقَف ما أطلقه الأمرُ معه (المترجماتُ تحت ninja)، فلا يكتب في ذاكرة ccache وهي تُحفظ. والشاهدُ أنبوبٌ
    # يرثه الأمرُ وأبناؤه stdout: لا تنتهي قراءتُه ما بقي أحدُهم حيًّا، فلا تُنتظر ثوانٍ ثابتة. وكلُّ حفيدٍ يكتب
    # رقمَه أوّلًا: فإن لم يُكتب فقد أُوقف قبل أن يولد، ولا ينجح الاختبارُ بلا حفيد.
    GRANDCHILD = "import os, time; print('pid', os.getpid(), flush=True); time.sleep(20)"

    def watch(self, call) -> str:
        r, w = os.pipe()
        sys.stdout.flush()
        saved = os.dup(1)
        os.dup2(w, 1)
        os.close(w)
        try:
            call()
        finally:
            os.dup2(saved, 1)
            os.close(saved)
        chunks = []
        reader = threading.Thread(target=lambda: chunks.extend(iter(lambda: os.read(r, 4096), b"")), daemon=True)
        reader.start()
        reader.join(10)
        out = b"".join(chunks).decode()
        if reader.is_alive():
            # بقي حيًّا: يُقتل هنا فلا يبقى بعد الاختبار، ثمّ يفشل.
            for pid in re.findall(r"pid (\d+)", out):
                with contextlib.suppress(OSError):
                    os.kill(int(pid), getattr(build_llvm.signal, "SIGKILL", build_llvm.signal.SIGTERM))
            reader.join(10)
            self.fail(f"بقي ما أطلقه الأمرُ حيًّا بعد إيقافه: {out!r}")
        os.close(r)
        self.assertIn("pid ", out, "لم يولد الحفيدُ قبل الإيقاف، فلم يُختبر شيء")
        return out

    def expire(self, parent: str, grace: float = 2) -> None:
        # المهلةُ ثانية (أقلُّ ما يقبله run)، ومهلةُ SIGTERM قصيرة: فإن لم يُجب أحدٌ لم يُنتظر ثلاثون ثانية.
        stack, err = quiet()
        stack.enter_context(mock.patch.object(build_llvm, "STOP_GRACE_SECONDS", grace))
        with stack, self.assertRaises(SystemExit):
            build_llvm.run([sys.executable, "-c", parent], None, deadline=build_llvm.time.monotonic())
        self.assertIn("--deadline-minutes", err.getvalue())

    def test_deadline_stops_children(self) -> None:
        # حفيدٌ في مجموعة أبيه.
        parent = (f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {self.GRANDCHILD!r}]); "
                  "time.sleep(20)")
        self.watch(lambda: self.expire(parent))

    @unittest.skipIf(os.name == "nt", "مجموعاتُ العمليّات وSIGTERM في POSIX، وعلى Windows يتبع taskkill /T الأبناء")
    def test_deadline_reaches_ninja_commands(self) -> None:
        # ninja يضع كلَّ أمرٍ في مجموعةٍ وحده، فلا يبلغه SIGKILL لمجموعة ninja. ويلتقط SIGTERM فيرسله إلى
        # مجموعة كلِّ أمرٍ وينتظرها ثمّ يخرج: فيُرسَل SIGTERM أوّلًا، ويُمهَل حتّى يكتب أنّه انتهى.
        parent = (
            "import os, signal, subprocess, sys, time\n"
            f"child = subprocess.Popen([sys.executable, '-c', {self.GRANDCHILD!r}], start_new_session=True)\n"
            "def stop(*_):\n"
            "    os.killpg(child.pid, signal.SIGTERM)\n"
            "    child.wait()\n"
            "    time.sleep(0.2)\n"
            "    print('stopped', flush=True)\n"
            "    sys.exit(0)\n"
            "signal.signal(signal.SIGTERM, stop)\n"
            "time.sleep(20)\n")
        self.assertIn("stopped", self.watch(lambda: self.expire(parent)))

    @unittest.skipIf(os.name == "nt", "SIGTERM ثمّ SIGKILL في POSIX وحده")
    def test_deadline_kills_what_ignores_sigterm(self) -> None:
        # وما لم يخرج بعد مهلة SIGTERM يُقتل بـSIGKILL، ولا يُنتظر إلى أن ينتهي وحده.
        parent = (f"import signal, subprocess, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                  f"subprocess.Popen([sys.executable, '-c', {self.GRANDCHILD!r}]); time.sleep(20)")
        started = build_llvm.time.monotonic()
        self.watch(lambda: self.expire(parent, grace=0.3))
        self.assertLess(build_llvm.time.monotonic() - started, 8)

    def test_interrupt_stops_group(self) -> None:
        # وإلغاءُ العمل يبلغ السكربتَ وحده (KeyboardInterrupt في wait): فيُوقف المجموعةَ، ثمّ يُرفع كما هو.
        # والانتظارُ الأوّل يُقاطَع بعد ثانيةٍ يولد فيها الحفيد.
        waits = []

        class Interrupted(subprocess.Popen):
            def wait(self, timeout=None):
                waits.append(timeout)
                if len(waits) == 1:
                    build_llvm.time.sleep(1)
                    raise KeyboardInterrupt
                return super().wait(timeout)

        parent = (f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {self.GRANDCHILD!r}]); "
                  "time.sleep(20)")

        def call() -> None:
            stack, _ = quiet()
            stack.enter_context(mock.patch.object(build_llvm, "STOP_GRACE_SECONDS", 2))
            stack.enter_context(mock.patch.object(build_llvm.subprocess, "Popen", Interrupted))
            with stack, self.assertRaises(KeyboardInterrupt):
                build_llvm.run([sys.executable, "-c", parent], None)

        self.watch(call)


class Ccache(Temp):
    # ccache على المنصّات التي في [ccache]: التثبيتُ والإعدادُ والمفتاح. وما يفعله main في Main.
    @classmethod
    def setUpClass(cls) -> None:
        cls.recipe, _ = build_llvm.load_recipe()

    def test_recipe(self) -> None:
        spec = self.recipe["ccache"]
        self.assertIn("macos-x64", spec["hosts"])
        self.assertLessEqual(set(spec["hosts"]), set(build_llvm.HOSTS))
        self.assertRegex(spec["sha256"], SHA256)
        self.assertTrue(spec["url"].startswith(
            f"https://github.com/ccache/ccache/releases/download/v{spec['version']}/ccache-{spec['version']}-"), spec["url"])
        self.assertTrue(spec["url"].endswith(".tar.gz"))
        self.assertRegex(spec["max_size"], r"^[0-9]+G$")

    def test_definitions_add_launcher_only(self) -> None:
        # المشغِّلُ بمساره، ويُمرَّر إلى بناءَي builtins وruntimes. ولا LLVM_CCACHE_BUILD الذي يبحث في PATH.
        self.assertEqual(build_llvm.ccache_definitions(Path("/w/ccache-1/ccache")), [
            "-DCMAKE_C_COMPILER_LAUNCHER=/w/ccache-1/ccache",
            "-DCMAKE_CXX_COMPILER_LAUNCHER=/w/ccache-1/ccache",
            "-DLLVM_EXTERNAL_PROJECT_PASSTHROUGH=CMAKE_C_COMPILER_LAUNCHER;CMAKE_CXX_COMPILER_LAUNCHER",
        ])

    def test_env(self) -> None:
        # لا يُورث CCACHE_* من الجهاز، ويُحذف ccache.conf الذي رجع مع الذاكرة، والإعدادُ وحده ما كتبه السكربت.
        cache = self.tmp / "cache"
        cache.mkdir()
        (cache / "ccache.conf").write_bytes(b"prefix_command = /tmp/evil\n")
        (cache / "0").mkdir()
        conf = self.tmp / "ccache.conf"
        env = build_llvm.ccache_env({"PATH": "/bin", "CCACHE_DISABLE": "1", "CCACHE_RECACHE": "1",
                                     "ccache_prefix": "x", "CCACHE_CONFIGPATH": "/evil"}, cache, conf, "6G")
        self.assertEqual(env, {"PATH": "/bin", "CCACHE_CONFIGPATH": str(conf)})
        self.assertFalse((cache / "ccache.conf").exists())
        self.assertTrue((cache / "0").is_dir(), "حُذف من الذاكرة غيرُ ccache.conf")
        self.assertEqual(conf.read_bytes().decode("utf-8").splitlines(), [
            f"cache_dir = {cache}", "max_size = 6G", "compiler_type = clang", "compiler_check = content",
            "sloppiness = pch_defines,time_macros"])
        # ومجلّدُ ذاكرةٍ لم يُستعد يُنشأ.
        build_llvm.ccache_env({}, self.tmp / "new", conf, "6G")
        self.assertTrue((self.tmp / "new").is_dir())

    def test_key(self) -> None:
        facts = {"xcode": "26.6", "xcode_build": "17F1", "macos_sdk": "26.5"}
        key = build_llvm.ccache_key(self.recipe, "macos-x64", facts)
        version, ccache = self.recipe["llvm"]["version"], self.recipe["ccache"]["version"]
        self.assertEqual(key, f"llvm-ccache-v1-macos-x64-{version}-ccache{ccache}-macos_sdk26.5-xcode26.6-xcode_build17F1")
        # يتغيّر بإصدار LLVM وإصدار ccache وأدوات المنصّة، ولا يتغيّر بالوصفة غيرِها.
        other = {
            "llvm": {**self.recipe, "llvm": {**self.recipe["llvm"], "version": "99.1.0"}},
            "ccache": {**self.recipe, "ccache": {**self.recipe["ccache"], "version": "9.9"}},
        }
        for name, recipe in other.items():
            with self.subTest(changed=name):
                self.assertNotEqual(build_llvm.ccache_key(recipe, "macos-x64", facts), key)
        self.assertNotEqual(build_llvm.ccache_key(self.recipe, "macos-x64", {**facts, "xcode_build": "17G1"}), key)
        same = {**self.recipe, "cmake": {**self.recipe["cmake"], "LLVM_ENABLE_LTO": "ON"}, "package": {"x": "y"}}
        self.assertEqual(build_llvm.ccache_key(same, "macos-x64", facts), key)

    def make_archive(self, members: dict[str, bytes]) -> Path:
        archive = self.tmp / "dl" / "ccache-9.9-darwin.tar.gz"
        archive.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive, "w:gz") as tar:
            for name, data in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return archive

    def install(self, archive: Path, said: str = "ccache version 9.9") -> Path:
        recipe = {"ccache": {"version": "9.9", "url": f"https://x/{archive.name}", "sha256": "0" * 64}}
        self.stack.enter_context(mock.patch.object(build_llvm, "fetch", return_value=archive))
        self.stack.enter_context(mock.patch.object(build_llvm, "tool_version", return_value=said))
        return build_llvm.install_ccache(recipe, archive.parent, self.tmp / "work")

    def test_install_extracts_ccache_only(self) -> None:
        archive = self.make_archive({"ccache-9.9-darwin/ccache": b"bin", "ccache-9.9-darwin/install.sh": b"rm -rf /"})
        exe = self.install(archive)
        self.assertEqual(exe, self.tmp / "work" / "ccache-9.9" / "ccache")
        self.assertEqual(exe.read_bytes(), b"bin")
        self.assertEqual(sorted(p.name for p in exe.parent.iterdir()), ["ccache"])
        if os.name != "nt":
            self.assertTrue(os.access(exe, os.X_OK))
        self.assertFalse((self.tmp / "work" / "ccache-9.9.partial").exists())

    def test_install_checks_version(self) -> None:
        archive = self.make_archive({"ccache-9.9-darwin/ccache": b"bin"})
        self.fails(self.install, archive, "ccache version 9.8", want="ccache version 9.8")

    def test_install_needs_member(self) -> None:
        archive = self.make_archive({"ccache-9.9-darwin/README.md": b"x"})
        self.fails(self.install, archive, want="ccache-9.9-darwin/ccache")


WORKFLOW = HERE.parent.parent / ".github" / "workflows" / "llvm.yml"


def mini_yaml(text: str):
    # قارئٌ لما في llvm.yml وحده: خرائطُ وقوائمُ خرائط بالإزاحة، وقيمٌ نصّيّة، وكتلُ «|». فـPyYAML ليس في Python
    # الذي يشغّل هذه الاختبارات في preflight، ولا تُضاف تبعيّة. وما لا يفهمه يبقى نصًّا. والقائمةُ سطرًا سطرًا
    # («- a») تُقرأ مزاحةً تحت مفتاحها، وفي عمود المفتاح نفسه، وكلتاهما YAML صحيح.
    lines = text.split("\n")
    pos = 0

    def indent(line: str) -> int:
        return len(line) - len(line.lstrip(" "))

    def skip() -> None:
        nonlocal pos
        while pos < len(lines) and (not lines[pos].strip() or lines[pos].lstrip().startswith("#")):
            pos += 1

    def scalar(s: str) -> str:
        s = s.strip()
        return s[1:-1] if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'" else s

    def block(at: int):
        nonlocal pos
        skip()
        if lines[pos].lstrip().startswith("- "):
            items = []
            while True:
                skip()
                if pos >= len(lines) or indent(lines[pos]) != at or not lines[pos].lstrip().startswith("- "):
                    return items
                lines[pos] = " " * (at + 2) + lines[pos].lstrip()[2:]
                items.append(block(at + 2))
        out = {}
        while True:
            skip()
            if pos >= len(lines) or indent(lines[pos]) != at or lines[pos].lstrip().startswith("- "):
                return out
            key, _, rest = lines[pos].strip().partition(":")
            rest = rest.strip()
            pos += 1
            if rest == "|":
                body = []
                while pos < len(lines) and (not lines[pos].strip() or indent(lines[pos]) > at):
                    body.append(lines[pos])
                    pos += 1
                out[key] = textwrap.dedent("\n".join(body)).strip("\n") + "\n"
            elif rest:
                out[key] = scalar(rest)
            else:
                skip()
                deeper = pos < len(lines) and (indent(lines[pos]) > at or
                                               (indent(lines[pos]) == at and lines[pos].lstrip().startswith("- ")))
                out[key] = block(indent(lines[pos])) if deeper else None

    return block(0)


GH_TOKEN = re.compile(r"\s*(?:('(?:[^']|'')*')|(&&|\|\||==|!=|!|\(|\))|([A-Za-z_][\w.\-]*))\s*")


def gh_eval(expr: str, ctx: dict):
    # مقيِّمٌ لما في شروط llvm.yml من تعابير GitHub: && و|| يعيدان أحدَ الطرفين، و! و== و!= (النصوصُ بلا حالة
    # الأحرف)، والدوالُّ always وsuccess وfailure. واسمٌ ليس في ctx خطأ، فلا يمرّ شرطٌ جديدٌ بلا حالةٍ تقيّمه.
    tokens, at, expr = [], 0, expr.strip()
    while at < len(expr):
        match = GH_TOKEN.match(expr, at)
        if not match or match.end() == at:
            raise ValueError(f"لا يُفهم: {expr[at:]!r}")
        tokens.append(("str", match[1][1:-1].replace("''", "'")) if match[1] else
                      ("op", match[2]) if match[2] else ("id", match[3]))
        at = match.end()
    truthy = lambda v: v not in (False, None, "", 0)
    equal = lambda a, b: a.lower() == b.lower() if isinstance(a, str) and isinstance(b, str) else a == b
    i = 0

    def peek():
        return tokens[i] if i < len(tokens) else (None, None)

    def take():
        nonlocal i
        i += 1
        return tokens[i - 1]

    def either():
        value = both()
        while peek() == ("op", "||"):
            take()
            right = both()
            value = value if truthy(value) else right
        return value

    def both():
        value = compare()
        while peek() == ("op", "&&"):
            take()
            right = compare()
            value = right if truthy(value) else value
        return value

    def compare():
        value = negate()
        while peek() in (("op", "=="), ("op", "!=")):
            op = take()[1]
            right = negate()
            value = equal(value, right) == (op == "==")
        return value

    def negate():
        if peek() == ("op", "!"):
            take()
            return not truthy(negate())
        return primary()

    def primary():
        kind, value = take()
        if (kind, value) == ("op", "("):
            inner = either()
            if take() != ("op", ")"):
                raise ValueError(expr)
            return inner
        if kind == "str":
            return value
        if peek() == ("op", "("):
            take()
            if take() != ("op", ")"):
                raise ValueError(expr)
            return {"always": True, "success": ctx["success"], "failure": not ctx["success"]}[value]
        if value in ("true", "false", "null"):
            return {"true": True, "false": False, "null": None}[value]
        return ctx[value]

    result = either()
    if i != len(tokens):
        raise ValueError(expr)
    return result


def gh_text(value: str, ctx: dict) -> str:
    def show(v) -> str:
        return {True: "true", False: "false", None: ""}[v] if isinstance(v, (bool, type(None))) else str(v)
    return re.sub(r"\$\{\{(.*?)\}\}", lambda m: show(gh_eval(m[1], ctx)), value)


def gh_runs(condition: str | None, ctx: dict) -> bool:
    # بلا دالّة حالةٍ في الشرط يضيف GitHub قبله success().
    condition = (condition or "true").strip()
    if condition.startswith("${{") and condition.endswith("}}"):
        condition = condition[3:-2]
    if not re.search(r"\b(always|success|failure|cancelled)\(", condition):
        condition = f"success() && ({condition})"
    return gh_eval(condition, ctx) not in (False, None, "", 0)


class Workflow(Temp):
    # خطواتُ ccache في عمل build من llvm.yml، وشرطُ عمل publish: تُقيَّم في كلّ حالة، فيُمسك هنا شرطٌ يقرأ الذاكرةَ
    # في النشر أو يحفظها بلا مفتاح. وما تفعله bash بها يُشغَّل حقًّا على POSIX، بـpython وgh مستبدَلَين.
    @classmethod
    def setUpClass(cls) -> None:
        cls.yml = mini_yaml(WORKFLOW.read_bytes().decode("utf-8"))
        cls.steps = {s["name"]: s for s in cls.yml["jobs"]["build"]["steps"] if "name" in s}

    def ctx(self, publish: bool, key: str, outcome: str = "success", save: str = "true",
            saved: str = "success") -> dict:
        return {"success": outcome != "failure", "inputs.publish": publish, "github.event_name": "workflow_dispatch",
                "github.ref": "refs/heads/main", "github.run_id": "71", "github.run_attempt": "2",
                "github.token": "t", "github.repository": "o/r", "matrix.host": "macos-x64",
                "needs.changes.outputs.full": "true", "steps.work.outputs.dir": "/w",
                "steps.ccache.outputs.key": key, "steps.ccache.outputs.dir": "/rt/ccache" if key else "",
                "steps.build.outcome": outcome, "steps.ccache-filled.outputs.save": save,
                "steps.ccache-save.outcome": saved}

    def cases(self):
        for publish in (False, True):
            for key in ("", "K"):
                for outcome in ("success", "failure", "skipped"):
                    for save in ("true", ""):
                        yield self.ctx(publish, key, outcome, save, "success" if save else "skipped")

    def env(self, step: str, ctx: dict) -> dict:
        return {k: gh_text(v, ctx) for k, v in (self.steps[step].get("env") or {}).items()}

    def test_parsed(self) -> None:
        # القارئُ قرأ الملفَّ كما هو: فلا تمرّ الاختباراتُ التالية على خطواتٍ لم يجدها.
        names = [s.get("name") for s in self.yml["jobs"]["build"]["steps"]]
        order = ["ccache key", "ccache restore", "build", "ccache filled", "ccache save", "ccache prune"]
        self.assertEqual([n for n in names if n in order], order)
        self.assertEqual([self.steps[n].get("id") for n in order[:-1]],
                         ["ccache", None, "build", "ccache-filled", "ccache-save"])
        self.assertIn("--ccache-key", self.steps["ccache key"]["run"])
        self.assertEqual(self.steps["ccache restore"]["uses"].split("@")[0], "actions/cache/restore")
        self.assertEqual(self.steps["ccache save"]["uses"].split("@")[0], "actions/cache/save")
        self.assertEqual(self.yml["jobs"]["build"]["permissions"], {"contents": "read", "actions": "write"})

    def test_publish_release_name(self) -> None:
        # اسمُ الإصدار من release_name في خطوة checksums، ويصل إلى draft وpublish. وفارغًا يوقف الخطوة،
        # فلا تُنشر مسودّةٌ بالوسم «llvm-» وتثبت.
        steps = {step.get("name"): step for step in self.yml["jobs"]["publish"]["steps"]}
        self.assertIn("b.release_name(b.load_recipe()[0])", steps["checksums"]["run"])
        self.assertIn('echo "release=$release" >> "$GITHUB_OUTPUT"', steps["checksums"]["run"])
        self.assertEqual(steps["checksums"].get("id"), "sums")
        for name in ("draft", "publish"):
            with self.subTest(step=name):
                self.assertEqual(steps[name]["env"]["RELEASE"], "${{ steps.sums.outputs.release }}")
                self.assertIn('tag="llvm-${RELEASE:?}"', steps[name]["run"])
                self.assertNotIn("$VERSION", steps[name]["run"])

    def test_publish_never_reads_cache(self) -> None:
        # قرارُ المالك: بناءُ النشر لا يقرأ الذاكرة. فلا تُستعاد فيه، ويُعطى --ccache-cold فيرفض ما وجد.
        publish_if = self.yml["jobs"]["publish"]["if"]
        for ctx in self.cases():
            with self.subTest(publish=ctx["inputs.publish"], key=ctx["steps.ccache.outputs.key"]):
                # والاستعادةُ قبل البناء، فما قبلها نجح.
                restored = gh_runs(self.steps["ccache restore"].get("if"), {**ctx, "success": True})
                env = self.env("build", ctx)
                if gh_runs(publish_if, {**ctx, "success": True}):
                    self.assertFalse(restored, "النشرُ يستعيد الذاكرة")
                    self.assertEqual(env["COLD"], "--ccache-cold")
                if ctx["inputs.publish"]:
                    self.assertFalse(restored)
                else:
                    self.assertEqual(env["COLD"], "")
                    self.assertEqual(restored, bool(ctx["steps.ccache.outputs.key"]))
        self.assertFalse(gh_runs(publish_if, {**self.ctx(False, "K"), "success": True}))
        self.assertTrue(gh_runs(publish_if, {**self.ctx(True, "K"), "success": True}))

    def test_ccache_only_with_key(self) -> None:
        # ومفتاحٌ فارغٌ (منصّةٌ ليست في [ccache]) لا ccache فيه ولا ذاكرة: لا --ccache، ولا استعادةَ ولا حفظ.
        for ctx in self.cases():
            key = ctx["steps.ccache.outputs.key"]
            with self.subTest(key=key, outcome=ctx["steps.build.outcome"]):
                self.assertEqual(self.env("build", ctx)["CCACHE"], "/rt/ccache" if key else "")
                if not key:
                    for step in ("ccache restore", "ccache filled"):
                        self.assertFalse(gh_runs(self.steps[step].get("if"), ctx), step)

    def test_saved_after_failure_when_filled(self) -> None:
        # ويُحفظ بعد الفشل والمهلة أيضًا، ولا يُحفظ ما لا مدخلَ فيه، ولا بعد بناءٍ تُخطّي. ويُنظَّف بعد حفظٍ نجح وحده.
        for ctx in self.cases():
            key, outcome = ctx["steps.ccache.outputs.key"], ctx["steps.build.outcome"]
            with self.subTest(key=key, outcome=outcome, save=ctx["steps.ccache-filled.outputs.save"]):
                filled = gh_runs(self.steps["ccache filled"].get("if"), ctx)
                self.assertEqual(filled, bool(key) and outcome != "skipped")
                # وخطوةٌ لم تُشغَّل لا مخرَجَ لها.
                after = {**ctx, "steps.ccache-filled.outputs.save": ctx["steps.ccache-filled.outputs.save"] if filled else ""}
                saved = gh_runs(self.steps["ccache save"].get("if"), after)
                self.assertEqual(saved, filled and ctx["steps.ccache-filled.outputs.save"] == "true")
                for outcome_of_save in ("success", "failure", "skipped"):
                    self.assertEqual(gh_runs(self.steps["ccache prune"].get("if"),
                                             {**ctx, "steps.ccache-save.outcome": outcome_of_save}),
                                     outcome_of_save == "success")
        self.assertEqual(self.steps["ccache prune"].get("continue-on-error"), "true")

    def test_keys_agree(self) -> None:
        # ما يُحفظ باسمٍ فريدٍ لكلّ تشغيل، تجده الاستعادةُ التالية ببادئته، ولا يحذفه التنظيف.
        ctx = self.ctx(False, "K")
        restore = {k: gh_text(v, ctx) for k, v in self.steps["ccache restore"]["with"].items()}
        save = {k: gh_text(v, ctx) for k, v in self.steps["ccache save"]["with"].items()}
        prune = self.env("ccache prune", ctx)
        self.assertEqual(save["key"], "K-71-2")
        self.assertEqual(restore["key"], save["key"])
        self.assertEqual(prune["SAVED"], save["key"])
        self.assertEqual(restore["restore-keys"], "K-")
        self.assertEqual(prune["PREFIX"], "K-")
        self.assertEqual(prune["REF"], "refs/heads/main")
        self.assertEqual({restore["path"], save["path"]}, {"/rt/ccache"})

    # ── ما تفعله bash بالخطوات، حقًّا ──
    def bash(self, step: str, env: dict, fakes: dict[str, str]) -> subprocess.Popen:
        # كما يشغّلها GitHub: bash --noprofile --norc -eo pipefail، والأدواتُ المستبدَلة أوّلَ PATH.
        bin_dir = self.tmp / "fake-bin"
        bin_dir.mkdir(exist_ok=True)
        for name, body in fakes.items():
            (bin_dir / name).write_bytes(("#!/bin/sh\n" + body).encode("utf-8"))
            (bin_dir / name).chmod(0o755)
        script = self.tmp / "step.sh"
        script.write_bytes(self.steps[step]["run"].encode("utf-8"))
        (self.tmp / "github_output").write_bytes(b"")
        return subprocess.Popen(["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.tmp,
                                env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                                     "GITHUB_OUTPUT": str(self.tmp / "github_output"),
                                     "RUNNER_TEMP": str(self.tmp), **env})

    def finished(self, proc: subprocess.Popen) -> None:
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, err.decode("utf-8", "replace"))

    @unittest.skipIf(os.name == "nt", "خطواتُ bash على POSIX، كما في preflight")
    def test_build_step_argv(self) -> None:
        # الخطوةُ تستبدل نفسَها بـpython (exec)، فإليه يصل SIGINT الإلغاء. ووسائطُه في كلّ حالة يقبلها build_llvm.py.
        fake = 'echo "$$" > "$OUT.pid"\nprintf "%s\\n" "$@" > "$OUT"\n'
        out = self.tmp / "argv"
        work = self.tmp / "work"
        work.mkdir()
        for publish in (False, True):
            for key in ("", "K"):
                with self.subTest(publish=publish, key=key):
                    proc = self.bash("build", {**self.env("build", self.ctx(publish, key)), "OUT": str(out)},
                                     {"python": fake})
                    self.finished(proc)
                    self.assertEqual(int(Path(f"{out}.pid").read_text()), proc.pid, "بلا exec")
                    argv = out.read_text(encoding="utf-8").splitlines()
                    self.assertEqual(argv[0], "tools/llvm_build/build_llvm.py")
                    flags = [a for a in argv if a.startswith("--ccache")]
                    self.assertEqual(flags, (["--ccache"] + (["--ccache-cold"] if publish else [])) if key else [])
                    if key:
                        self.assertEqual(argv[argv.index("--ccache") + 1], "/rt/ccache")
                    # والوسائطُ نفسُها مقبولةٌ في build_llvm.py (--dry-run لا يبني ولا يكتب).
                    args = [str(work) if a == "/w" else a for a in argv[1:]]
                    result = subprocess.run([sys.executable, str(HERE / "build_llvm.py"), *args, "--dry-run"],
                                            capture_output=True, text=True, encoding="utf-8", cwd=self.tmp,
                                            env={**os.environ, "PYTHONIOENCODING": "utf-8",
                                                 "PYTHONDONTWRITEBYTECODE": "1"})
                    self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.listdir(work), [])

    @unittest.skipIf(os.name == "nt", "خطواتُ bash على POSIX، كما في preflight")
    def test_filled_step(self) -> None:
        # ذاكرةٌ ليس فيها إلّا ملفّاتُ ccache التي ليست مداخل فارغة، فلا تُحفظ فوق ما قبلها.
        cache = self.tmp / "ccache"
        for rel in ("ccache.conf", "CACHEDIR.TAG", "stats", "0/stats", "0/stats.lock", "1/x.alive", "tmp/abc.tmp"):
            (cache / rel).parent.mkdir(parents=True, exist_ok=True)
            (cache / rel).write_bytes(b"")
        self.finished(self.bash("ccache filled", {"DIR": str(cache)}, {}))
        self.assertEqual((self.tmp / "github_output").read_bytes(), b"")
        (cache / "0" / "a").mkdir()
        (cache / "0" / "a" / "bcdefR").write_bytes(b"x")
        self.finished(self.bash("ccache filled", {"DIR": str(cache)}, {}))
        self.assertEqual((self.tmp / "github_output").read_bytes(), b"save=true\n")

    @unittest.skipIf(os.name == "nt", "خطواتُ bash على POSIX، كما في preflight")
    def test_prune_step(self) -> None:
        # يُحذف ما قبل المحفوظ على المرجع نفسه وحده، ولا يُحذف شيءٌ ما لم يُرَ المحفوظُ في القائمة.
        gh = 'echo "$*" >> "$GH_LOG"\nif [ "$2" = list ]; then printf "%s" "$GH_CACHES"; fi\n'
        env = self.env("ccache prune", self.ctx(False, "K"))
        log = self.tmp / "gh.log"
        for caches, deleted in (("11 K-5-1\n12 K-71-2\n13 K-60-1\n", ["11", "13"]),
                                ("11 K-5-1\n13 K-60-1\n", []), ("", [])):
            with self.subTest(caches=caches):
                log.write_bytes(b"")
                self.finished(self.bash("ccache prune", {**env, "GH_LOG": str(log), "GH_CACHES": caches}, {"gh": gh}))
                calls = log.read_text(encoding="utf-8").splitlines()
                self.assertIn("--key K- --ref refs/heads/main", calls[0])
                self.assertEqual(calls[1:], [f"cache delete {i}" for i in deleted])


def flow_list(value) -> list[str]:
    # «[a, b]» كما يتركها mini_yaml نصًّا، و«['a']» مثلُ «[a]». والقائمةُ سطرًا سطرًا («- a») يقرؤها mini_yaml
    # قائمةَ خرائط ({"a": None})، فتُقبل هي أيضًا، ولا يفشل الاختبارُ لتغيير الكتابة وحدها.
    if isinstance(value, list):
        items = [next(iter(item)) if isinstance(item, dict) and len(item) == 1 else item for item in value]
        assert all(isinstance(item, str) for item in items), value
        return [item.strip().strip("'\"") for item in items]
    # وتعليقٌ في آخر السطر («[main]  # …») يتركه mini_yaml في القيمة.
    value = re.sub(r"\s+#.*$", "", value).strip()
    assert value.startswith("[") and value.endswith("]"), value
    return [item.strip().strip("'\"") for item in value[1:-1].split(",") if item.strip()]


class VerdictJob(unittest.TestCase):
    # عملُ الحكم في llvm.yml هو الفحصُ الإلزاميّ «llvm (verdict)». وما يقرّره ci_decide.py لا ينفع إن لم يُشغَّل
    # الحكمُ بعد فشل البناء، أو قرأ نتيجةَ عملٍ آخر، أو حمل الاسمَ الإلزاميّ في قياس، أو لم يُشغَّل في طلبٍ ما.
    @classmethod
    def setUpClass(cls) -> None:
        cls.yml = mini_yaml(WORKFLOW.read_bytes().decode("utf-8"))
        cls.job = cls.yml["jobs"]["verdict"]

    def test_runs_after_any_result(self) -> None:
        # المتخطّى يُحسب نجاحًا في حماية الفرع: فبلا always() يُتخطّى الحكمُ إن فشل البناء، فيُدمج ما فشل.
        self.assertIn(self.job["if"].replace(" ", ""), ("always()", "${{always()}}"))
        self.assertEqual(set(flow_list(self.job["needs"])), {"changes", "preflight", "source", "build"})

    def test_reads_the_right_jobs(self) -> None:
        env = self.job["steps"][-1]["env"]
        want = {"RECIPE": "needs.changes.outputs.recipe", "BUILD": "needs.changes.outputs.build",
                "REUSE": "needs.changes.outputs.reuse", "FULL": "needs.changes.outputs.full",
                "DIGEST": "needs.changes.outputs.digest", "CHANGES": "needs.changes.result",
                "PREFLIGHT": "needs.preflight.result", "SOURCE": "needs.source.result",
                "BUILT": "needs.build.result"}
        for name, expr in want.items():
            with self.subTest(name=name):
                self.assertEqual(env[name].replace(" ", ""), "${{" + expr + "}}")
        self.assertIn("ci_decide.py verdict", self.job["steps"][-1]["run"])
        # وما يكتبه عملُ changes هو ما يقرؤه الحكم.
        outputs = self.yml["jobs"]["changes"]["outputs"]
        for key in ("recipe", "build", "reuse", "full", "digest"):
            self.assertEqual(outputs[key].replace(" ", ""), "${{steps.c.outputs." + key + "}}")
        # ولا يكتب في GITHUB_OUTPUT إلّا ما أخرجه ci_decide.py والمصفوفة: فسطرٌ يُضاف بعدهما يغلب ما قبله.
        changes = self.yml["jobs"]["changes"]
        step = changes["steps"][-1]
        self.assertEqual(step.get("id"), "c")
        # وقبل القرار إخراجُ الشفرة وحده، فلا خطوةَ تغيّر ci_decide.py أو تكتب في GITHUB_ENV أو GITHUB_PATH.
        # ومدخلاتُه هذه وحدها، كلٌّ من موضعه: فـEVENT ثابتًا pull_request يجعل التشغيلَ اليدويّ حكمًا ناجحًا بلا بناء
        # على رأس الفرع، وBASH_ENV أو PATH يبدّلان ما يُشغَّل.
        self.assertEqual(len(changes["steps"]), 2)
        self.assertTrue(changes["steps"][0]["uses"].startswith("actions/checkout@"))
        self.assertNotIn("env", changes)
        want = {"EVENT": "github.event_name", "ACTION": "github.event.action", "LABEL": "github.event.label.name",
                "LABELED": "contains(github.event.pull_request.labels.*.name,'llvm-build')",
                "HOSTS": "inputs.hosts", "PUBLISH": "inputs.publish", "REF": "github.ref",
                "SHA": "github.event.pull_request.head.sha||github.sha", "BEFORE": "github.event.before",
                "GH_TOKEN": "github.token", "GH_REPO": "github.repository"}
        self.assertEqual(set(step["env"]), set(want) | {"PYTHONDONTWRITEBYTECODE"})
        for name, expr in want.items():
            with self.subTest(name=name):
                self.assertEqual(step["env"][name].replace(" ", ""), "${{" + expr + "}}")
        run = [line.strip() for line in step["run"].strip().splitlines()]
        self.assertEqual(run, ['DECISION="$RUNNER_TEMP/decision" python3 tools/llvm_build/ci_decide.py changes',
                               'matrix=$(python3 tools/llvm_build/hosts_matrix.py)',
                               '{ cat "$RUNNER_TEMP/decision"; echo "matrix=$matrix"; } >> "$GITHUB_OUTPUT"',
                               'echo "matrix=$matrix"'])

    def test_no_other_job_named_verdict(self) -> None:
        # الحمايةُ تأخذ أحدثَ فحصٍ بالاسم من أيّ سير عمل: فلا يحمل الاسمَ عملٌ غيرُ هذا، فيكتبَ نجاحًا فوق حكمٍ فاشل.
        # والامتدادان yml وyaml كلاهما سيرُ عملٍ في GitHub.
        for path in sorted([*WORKFLOW.parent.glob("*.yml"), *WORKFLOW.parent.glob("*.yaml")]):
            for key, job in mini_yaml(path.read_bytes().decode("utf-8"))["jobs"].items():
                if (path.name, key) == (WORKFLOW.name, "verdict"):
                    continue
                with self.subTest(file=path.name, job=key):
                    name = job.get("name") or key
                    # بلا حالة الأحرف، فلا يُستعمل الفرقُ فيها اسمًا آخرَ للاسم نفسه.
                    self.assertNotIn("verdict", name.lower())
                    # واسمٌ يُبنى بتعبيرٍ قد يعطي «llvm (verdict)» ولا يكتبه نصًّا (format، أو مصفوفة): فلا تعبيرَ في اسمٍ
                    # إلّا تعبيرا البوّابة والبناء، وكلاهما مثبَّتٌ في اختبار.
                    pinned = (path.name, key) in {("gate.yml", "gate"), (WORKFLOW.name, "build")}
                    if "${{" in name:
                        self.assertTrue(pinned)
                    # وGitHub يُلحق قيمَ المصفوفة باسم الفحص إن لم يكن في الاسم تعبيرُ مصفوفة: فعملٌ اسمُه llvm
                    # ومصفوفتُه [verdict] فحصُه «llvm (verdict)». فلا مصفوفةَ إلّا في العملين المثبَّتين.
                    if not pinned:
                        self.assertNotIn("matrix", job.get("strategy") or {})
        # وتعبيرُ عمل البناء اسمُ المنصّة، والمنصّاتُ ثابتةٌ في hosts_matrix.py، فلا منصّةَ اسمُها verdict.
        self.assertEqual(mini_yaml(WORKFLOW.read_bytes().decode("utf-8"))["jobs"]["build"]["name"],
                         "llvm (${{ matrix.host }})")
        self.assertFalse(any("verdict" in host.lower() for host in hosts_matrix.RUNNERS))

    def test_cannot_pass_by_itself(self) -> None:
        # حكمٌ يُخفي فشلَ ci_decide.py ينجح، والناجحُ يُدمج: فلا continue-on-error، ولا شرطَ على الخطوة (المتخطّاةُ
        # تُنجح العمل)، ولا أمرَ بعد ci_decide.py ولا «||» يبدّل رمزَ خروجه. وshell: bash في GitHub هو -eo pipefail.
        step = self.job["steps"][-1]
        # وقبله إخراجُ الشفرة وحده، فلا خطوةَ تغيّر ci_decide.py أو تكتب في GITHUB_ENV أو GITHUB_PATH.
        self.assertEqual(len(self.job["steps"]), 2)
        self.assertTrue(self.job["steps"][0]["uses"].startswith("actions/checkout@"))
        self.assertNotIn("run", self.job["steps"][0])
        self.assertNotIn("env", self.job)
        self.assertNotIn("defaults", self.job)
        self.assertNotIn("continue-on-error", self.job)
        for s in self.job["steps"]:
            self.assertNotIn("continue-on-error", s)
        self.assertNotIn("if", step)
        self.assertEqual(step.get("shell"), "bash")
        lines = [line.strip() for line in step["run"].strip().splitlines()]
        self.assertEqual(lines[-1], "python3 tools/llvm_build/ci_decide.py verdict")
        self.assertFalse(any("||" in line or re.search(r"\bexit\b(?!-)", line) for line in lines), lines)
        # وما قبله طباعةٌ وحدها، فلا يُعرَّف python3 ولا يُغيَّر PATH ولا يُشغَّل أمرٌ آخر.
        for line in lines[:-1]:
            self.assertTrue(line.startswith("echo ") and not re.search(r"[;&|`<>]|\$\(", line), line)
        # ويسأل عن حكمٍ سابقٍ على رأس الطلب، لا على إيداع الدمج، وبإذن قراءة الفحوص.
        self.assertEqual(self.job["permissions"], {"contents": "read", "checks": "read", "actions": "read"})
        env = step["env"]
        want = {"SHA": "github.event.pull_request.head.sha||github.sha", "BEFORE": "github.event.before",
                "GH_TOKEN": "github.token", "GH_REPO": "github.repository"}
        for name, expr in want.items():
            with self.subTest(name=name):
                self.assertEqual(env[name].replace(" ", ""), "${{" + expr + "}}")
        # ولا متغيّرَ غيرُ ما يقرؤه: فـBASH_ENV يُقرأ قبل السطر الأوّل فيعرّف python3 دالّةً تنجح.
        reads = {"RECIPE", "BUILD", "REUSE", "FULL", "DIGEST", "CHANGES", "PREFLIGHT", "SOURCE", "BUILT"}
        self.assertEqual(set(env), reads | set(want) | {"PYTHONDONTWRITEBYTECODE"})

    def test_name(self) -> None:
        # في طلب الدمج الاسمُ اسمُ الحكم دائمًا، ولو فشل عملُ changes (full فارغ). وفي التشغيل اليدويّ اسمُ الحكم
        # للمنصّات الستّ وحدها، وما سواه قياس، ولو فشل changes لخطأٍ في hosts.
        cases = [("pull_request", "true", "llvm (verdict)"), ("pull_request", "", "llvm (verdict)"),
                 ("pull_request", "false", "llvm (verdict)"), ("workflow_dispatch", "true", "llvm (verdict)"),
                 ("workflow_dispatch", "false", "llvm (measure)"), ("workflow_dispatch", "", "llvm (measure)")]
        for event, full, want in cases:
            with self.subTest(event=event, full=full):
                ctx = {"github.event_name": event, "needs.changes.outputs.full": full}
                self.assertEqual(gh_text(self.job["name"], ctx), want)

    def test_every_pull_request_to_main(self) -> None:
        # بلا paths، فيُحكم على كلّ طلب. وعلى طلبٍ هدفُه main وحده، فلا يبقى حكمٌ بالفرق عن فرعٍ آخر بعد تغيير
        # الهدف. وكلُّ حدثٍ يغيّر الرأسَ أو الوسمَ يعيد الحكم.
        # ولا يُشغَّل إلّا بطلب الدمج وباليد: فاسمُ الحكم يفرّق بينهما وحدهما، وci_decide.py يرفض غيرَهما.
        self.assertEqual(set(self.yml["on"]), {"pull_request", "workflow_dispatch"})
        pull = self.yml["on"]["pull_request"]
        self.assertNotIn("paths", pull)
        self.assertNotIn("paths-ignore", pull)
        self.assertEqual(flow_list(pull["branches"]), ["main"])
        # ونوعٌ جديدٌ كـedited يدخل مجموعةَ concurrency نفسها، فيلغي بناءً جاريًا: فلا يُضاف إلّا بقرار.
        self.assertEqual(set(flow_list(pull["types"])), {"opened", "synchronize", "reopened", "labeled", "unlabeled"})

    def test_gate_every_pull_request_to_main(self) -> None:
        # والبوّابةُ مثلُه: أدواتُها من الفرع الأساسيّ، فطلبٌ هدفُه فرعٌ آخر يُفحص بأدوات ذلك الفرع.
        gate = mini_yaml((WORKFLOW.parent / "gate.yml").read_bytes().decode("utf-8"))
        pull = gate["on"]["pull_request"]
        self.assertNotIn("paths", pull)
        self.assertNotIn("paths-ignore", pull)
        self.assertEqual(flow_list(pull["branches"]), ["main"])
        # وأحداثُه ما يعطيه GitHub بلا types (opened وsynchronize وreopened): فنوعٌ يُنقص يترك رأسًا بلا فحوص،
        # ونوعٌ يُزاد (edited) يعيد الفحصَ بلا داعٍ. فلا يُغيَّر إلّا بقرار.
        self.assertNotIn("types", pull)

    def test_gate_checks_published_package(self) -> None:
        # البوّابةُ تفحص حزمةَ منصّتها المنشورة: تقرأ بصمتَها، وتتخطّى بلاها، وتتحقّق أنّ السكربتَ يعرف المنصّة،
        # ثمّ تنزّلها وتفحصها بـ--verify. ولا خطوةَ فيها يُتجاوز فشلُها.
        gate = mini_yaml((WORKFLOW.parent / "gate.yml").read_bytes().decode("utf-8"))["jobs"]["gate"]
        steps = gate["steps"]
        names = [step.get("name") for step in steps]
        digest, package = steps[names.index("llvm package digest")], steps[names.index("llvm package")]
        self.assertLess(names.index("llvm package digest"), names.index("llvm package"))
        self.assertEqual(digest.get("id"), "llvm")
        self.assertNotIn("if", digest)
        # سطرُ البصمة يُشغَّل على الوصفة الحقيقيّة: لكلّ منصّةٍ بصمتُها في [package].
        recipe = build_llvm.load_recipe()[0]
        line = digest["run"].split("$(", 1)[1].split(")\n", 1)[0].replace("\\\n", " ")
        code = re.search(r"-c '([^']*)'", line).group(1)
        for host in build_llvm.HOSTS:
            with self.subTest(host=host):
                out = subprocess.run([sys.executable, "-c", code, str(build_llvm.RECIPE), host],
                                     capture_output=True, text=True, check=True).stdout.strip()
                self.assertEqual(out, recipe.get("package", {}).get(host, ""))
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "llvm_build.toml"
            empty.write_bytes(b"[llvm]\nversion = \"1\"\n\n[package]\n")
            out = subprocess.run([sys.executable, "-c", code, str(empty), "linux-x64"],
                                 capture_output=True, text=True, check=True).stdout
        self.assertEqual(out, "\n")
        self.assertIn('"${{ matrix.platform }}"', line)
        self.assertIn('echo "sha=$sha" >> "$GITHUB_OUTPUT"', digest["run"])
        # بلا بصمةٍ تُتخطّى، وببصمةٍ تعمل.
        self.assertFalse(gh_eval(package["if"], {"steps.llvm.outputs.sha": ""}))
        self.assertTrue(gh_eval(package["if"], {"steps.llvm.outputs.sha": "a" * 64}))
        run = package["run"]
        self.assertIn("fetch_llvm.this_host()", run)
        self.assertIn('if [ "$host" != "${{ matrix.platform }}" ]; then', run)
        self.assertIn("exit 1", run)
        self.assertTrue(run.endswith('python tools/llvm_build/fetch_llvm.py --dest "$RUNNER_TEMP/llvm" --verify '
                                     '&& rm -rf "$RUNNER_TEMP/llvm"\n'), run)
        for step in steps:
            with self.subTest(step=step.get("name") or step.get("uses")):
                self.assertNotIn("continue-on-error", step)
        self.assertNotIn("continue-on-error", gate)

    def test_gate_name_and_tools(self) -> None:
        # «gate (…)» فحصٌ إلزاميّ، فلا يحمله إلّا طلبُ الدمج والدفعُ إلى main. فالتشغيلُ اليدويّ يأخذ أدواتِ الفرض
        # من الإيداع نفسه (لا base_ref فيه)، فلو حمل الاسمَ لكتب على رأس طلبٍ نجاحًا بأدواتٍ أضعفها الطلب.
        gate = mini_yaml((WORKFLOW.parent / "gate.yml").read_bytes().decode("utf-8"))["jobs"]["gate"]
        # لكلّ مدخلٍ في المصفوفة بقيمه هو، فلا يعطي الاسمُ «llvm» لمدخلٍ منصّتُه verdict. والمنصّاتُ الستّ نفسُها.
        include = gate["strategy"]["matrix"]["include"]
        self.assertEqual(sorted(entry["platform"] for entry in include), sorted(hosts_matrix.RUNNERS))
        for entry in include:
            ctx = {f"matrix.{key}": value for key, value in entry.items()}
            for event, name, runner in (("pull_request", "gate", "runner"), ("push", "gate", "runner"),
                                        ("schedule", "latest", "latest"), ("workflow_dispatch", "latest", "latest")):
                with self.subTest(platform=entry["platform"], event=event):
                    ctx["github.event_name"] = event
                    self.assertEqual(gh_text(gate["name"], ctx), f"{name} ({entry['platform']})")
                    self.assertEqual(gh_text(gate["runs-on"], ctx), entry[runner])
        # وأدواتُ الفرض من الفرع الأساسيّ في الطلب (القاعدة ٨١)، وكلُّ فحصٍ يشغّلها منه.
        base = [s for s in gate["steps"] if (s.get("with") or {}).get("path") == "_base"]
        self.assertEqual(len(base), 1)
        self.assertEqual(base[0]["with"]["ref"].replace(" ", ""), "${{github.base_ref||github.sha}}")
        runs = [s["run"] for s in gate["steps"] if "tools/checks/check.py" in s.get("run", "")]
        self.assertTrue(runs)
        for run in runs:
            self.assertTrue(run.startswith("python _base/tools/checks/check.py "), run)


class HostsMatrix(unittest.TestCase):
    # مصفوفةُ llvm.yml: المنصّاتُ الستّ نفسُها التي في الوصفة وفي build_llvm، أو بعضُها.
    def test_all_hosts_match_recipe(self) -> None:
        recipe, _ = build_llvm.load_recipe()
        hosts = [row["host"] for row in hosts_matrix.matrix("all")["include"]]
        self.assertEqual(sorted(hosts), sorted(recipe["host"]))
        self.assertEqual(sorted(hosts), sorted(build_llvm.HOSTS))

    def test_subset(self) -> None:
        rows = hosts_matrix.matrix("macos-x64, linux-arm64")["include"]
        self.assertEqual([r["host"] for r in rows], ["linux-arm64", "macos-x64"])

    def test_unknown_rejected(self) -> None:
        for wanted in ("macos-x86", ",", "linux-x64,freebsd"):
            with self.subTest(wanted=wanted), self.assertRaises(ValueError):
                hosts_matrix.matrix(wanted)


class HostsMatrixMain(unittest.TestCase):
    # كما يشغّله llvm.yml: HOSTS من البيئة، وJSON على سطرٍ واحد، وخطأٌ برمزٍ غيرِ صفر.
    def run_matrix(self, hosts: str | None) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k != "HOSTS"}
        if hosts is not None:
            env["HOSTS"] = hosts
        return subprocess.run([sys.executable, str(HERE / "hosts_matrix.py")], capture_output=True,
                              text=True, encoding="utf-8",
                              env={**env, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"})

    def test_env(self) -> None:
        import json
        one = self.run_matrix("linux-x64")
        self.assertEqual(one.returncode, 0, one.stderr)
        self.assertEqual(json.loads(one.stdout), {"include": [{"host": "linux-x64", "runner": "ubuntu-22.04"}]})
        self.assertEqual(len(json.loads(self.run_matrix(None).stdout)["include"]), 6)
        self.assertNotEqual(self.run_matrix("freebsd").returncode, 0)


class SanitizerRuntimes(Temp):
    # مكتباتُ الكاشفات أنماطُ glob، ويجب أن يطابق كلٌّ منها ملفًّا.
    def test_glob_patterns(self) -> None:
        (self.tmp / "lib" / "clang" / "23" / "lib" / "windows").mkdir(parents=True)
        (self.tmp / "lib" / "clang" / "23" / "lib" / "windows" / "clang_rt.asan_dynamic-x86_64.lib").write_bytes(b"")
        found = "lib/clang/23/lib/*/clang_rt.asan_dynamic*.lib"
        gone = "lib/clang/23/lib/darwin/libclang_rt.osx.a"
        self.assertEqual(build_llvm.missing_runtimes(self.tmp, [found, gone]), [gone])


class Verify(Temp):
    # verify() نفسُها بـllvm-config مزيَّف: ما يعيده لكلّ علَمٍ مستبدَل.
    RECIPE = {
        "llvm": {"version": "23.1.3", "targets": ["X86", "AArch64"]},
        "cmake": {"CMAKE_BUILD_TYPE": "Release"},
    }
    GOOD = {"--version": "23.1.3", "--assertion-mode": "ON", "--build-mode": "Release",
            "--shared-mode": "static", "--targets-built": "X86 AArch64"}

    def setUp(self) -> None:
        super().setUp()
        self.install = self.tmp / "install"
        (self.install / "bin").mkdir(parents=True)
        exe = "llvm-config.exe" if os.name == "nt" else "llvm-config"
        (self.install / "bin" / exe).write_bytes(b"")
        self.answers = dict(self.GOOD)

        def fake(command, **kw):
            return subprocess.CompletedProcess(command, 0, stdout=self.answers[command[1]] + "\n", stderr="")

        self.stack.enter_context(mock.patch.object(build_llvm.subprocess, "run", side_effect=fake))

    def verify(self, entry: dict) -> dict:
        return build_llvm.verify(self.RECIPE, entry, self.install)

    def test_good(self) -> None:
        self.assertEqual(self.verify({}), {})

    def test_wrong_answer_fails(self) -> None:
        for flag, bad in (("--assertion-mode", "OFF"), ("--shared-mode", "shared"), ("--version", "23.1.2"),
                          ("--targets-built", "AArch64 X86")):
            with self.subTest(flag=flag):
                self.answers = {**self.GOOD, flag: bad}
                self.fails(self.verify, {}, want=flag)

    def test_missing_llvm_config(self) -> None:
        for path in (self.install / "bin").iterdir():
            path.unlink()
        self.fails(self.verify, {}, want="llvm-config")

    def test_missing_sanitizer_fails(self) -> None:
        self.fails(self.verify, {"sanitizer_runtimes": ["lib/clang/23/lib/darwin/x.dylib"]}, want="x.dylib")

    def test_glibc(self) -> None:
        elf = self.install / "lib" / "x.so"
        elf.parent.mkdir()
        elf.write_bytes(b"\x7fELF" + b"GLIBC_2.34\x00")
        self.assertEqual(self.verify({"glibc_max": "2.34"}), {"glibc_needed": "2.34"})
        # 2.3.4 أقدمُ من 2.34 بالأرقام، لا بالنصّ.
        elf.write_bytes(b"\x7fELF" + b"GLIBC_2.3.4\x00")
        self.assertEqual(self.verify({"glibc_max": "2.34"}), {"glibc_needed": "2.3.4"})
        elf.write_bytes(b"\x7fELF" + b"GLIBC_2.35\x00")
        self.fails(self.verify, {"glibc_max": "2.34"}, want="2.35")

    def test_glibc_symlink_named_once(self) -> None:
        # الرابطُ الرمزيّ إلى ملفٍّ يتجاوز الحدّ لا يُسمّى، ويُسمّى هدفُه وحده.
        if not can_symlink(self.tmp):
            self.skipTest("لا روابطَ رمزيّةً هنا")
        (self.install / "bin" / "real").write_bytes(b"\x7fELF" + b"GLIBC_2.35\x00")
        os.symlink(self.install / "bin" / "real", self.install / "bin" / "link")
        self.fails(self.verify, {"glibc_max": "2.34"}, want="bin/real (2.35)")
        self.assertNotIn("bin/link", self.err.getvalue())

    def test_glibc_names_offenders(self) -> None:
        # الرسالةُ تسمّي ما يتجاوز الحدَّ وحده، فيُعرف ما يُصلح بلا بحث (كما كان llvm-exegesis على لينكس).
        for rel, versions in (("bin/llvm-exegesis", b"GLIBC_2.35\x00"), ("bin/ok", b"GLIBC_2.34\x00"),
                              ("lib/x.so", b"GLIBC_2.17\x00GLIBC_2.36\x00")):
            path = self.install / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\x7fELF" + versions)
        self.fails(self.verify, {"glibc_max": "2.34"}, want="2.36")
        message = self.err.getvalue()
        self.assertIn("bin/llvm-exegesis (2.35)", message)
        self.assertIn("lib/x.so (2.36)", message)
        self.assertNotIn("bin/ok", message)

    def test_glibc_offenders_capped(self) -> None:
        # عشرون اسمًا على الأكثر بترتيبٍ ثابت، وعددُ الباقي. وbin/a آخرُها في sorted (الكبيرةُ قبل الصغيرة)،
        # وأوّلُها في ترتيب NTFS، فيظهر إن فات الترتيب.
        for i in range(20):
            (self.install / "bin" / f"B{i:02}").write_bytes(b"\x7fELF" + b"GLIBC_2.35\x00")
        self.fails(self.verify, {"glibc_max": "2.34"}, want="bin/B19 (2.35)")
        self.assertNotIn("غيرُها", self.err.getvalue())
        self.err.seek(0)
        self.err.truncate()
        (self.install / "bin" / "a").write_bytes(b"\x7fELF" + b"GLIBC_2.35\x00")
        self.fails(self.verify, {"glibc_max": "2.34"}, want="bin/B19 (2.35)")
        self.assertIn("و1 غيرُها", self.err.getvalue())
        self.assertNotIn("bin/a", self.err.getvalue())

    def test_glibc_no_elf(self) -> None:
        # لا ELF في التثبيت: لا يُطلب شيءٌ من glibc، ولا ينهار max على قائمةٍ فارغة.
        self.assertEqual(self.verify({"glibc_max": "2.34"}), {"glibc_needed": "2.0"})

    def test_glibc_versions_per_file(self) -> None:
        (self.install / "bin" / "a").write_bytes(b"\x7fELF" + b"GLIBC_2.3.4\x00GLIBC_2.17\x00")
        # بعد bin/a في ترتيب NTFS: فإن بقي الأحدثُ من ملفٍّ سابق نُسب إليه 2.17.
        (self.install / "bin" / "b").write_bytes(b"\x7fELF" + b"GLIBC_2.2.5\x00")
        (self.install / "README").write_bytes(b"GLIBC_2.99\x00")
        # ليس ELF: llvm-config المزيّف فارغ، وREADME نصّ. و2.17 أحدثُ من 2.3.4.
        self.assertEqual(build_llvm.glibc_versions(self.install), {"bin/a": (17, 0), "bin/b": (2, 5)})
        self.assertEqual(build_llvm.glibc_text((3, 4)), "2.3.4")
        self.assertEqual(build_llvm.glibc_text((17, 0)), "2.17")


class CheckBootstrap(Temp):
    # بعد الفكّ وقبل cmake: يفشل في دقائق ما كان سيفشل بعد ساعات البناء.
    def setUp(self) -> None:
        super().setUp()
        self.boot = self.tmp / "boot"
        (self.boot / "bin").mkdir(parents=True)
        (self.boot / "lib" / "clang" / "23" / "lib" / "linux").mkdir(parents=True)
        for rel in ("bin/clang", "bin/llvm-mt.exe", "lib/clang/23/lib/linux/libclang_rt.asan.a"):
            (self.boot / rel).write_bytes(b"")
        self.entry = {
            "copy_from_bootstrap": ["bin/clang", "lib/clang"],
            "cmake": {"CMAKE_MT": "{bootstrap}/bin/llvm-mt.exe", "OTHER": "ON"},
            "sanitizer_runtimes": ["lib/clang/23/lib/*/libclang_rt.asan.a"],
        }

    def test_complete(self) -> None:
        build_llvm.check_bootstrap(self.entry, self.boot)

    def test_missing_copy(self) -> None:
        self.entry["copy_from_bootstrap"].append("bin/ld64.lld.exe")
        self.fails(build_llvm.check_bootstrap, self.entry, self.boot, want="bin/ld64.lld.exe")

    def test_missing_cmake_tool(self) -> None:
        (self.boot / "bin" / "llvm-mt.exe").unlink()
        self.fails(build_llvm.check_bootstrap, self.entry, self.boot, want="bin/llvm-mt.exe")

    def test_missing_sanitizer(self) -> None:
        (self.boot / "lib" / "clang" / "23" / "lib" / "linux" / "libclang_rt.asan.a").unlink()
        self.fails(build_llvm.check_bootstrap, self.entry, self.boot, want="libclang_rt.asan.a")


class Main(Temp):
    # main() بلا بناء: ما ينزّله ويفكّه ويشغّله مستبدَل، ويُسجَّل ما يُستدعى.
    def setUp(self) -> None:
        super().setUp()
        self.work = self.tmp / "work"
        self.calls, self.envs, self.fail_on = [], [], None
        patch = lambda name, **kw: self.stack.enter_context(mock.patch.object(build_llvm, name, **kw))
        patch("fetch", side_effect=lambda url, sha, d: self.calls.append(("fetch", url)) or d / "x.tar.xz")
        patch("extract", side_effect=lambda archive, parent, keep, root_name=None: parent / "root")
        patch("check_bootstrap", side_effect=lambda entry, boot: self.calls.append(("check_bootstrap",)))
        patch("run", side_effect=self.run_command)
        patch("copy_from_bootstrap", side_effect=lambda entry, boot, install: self.calls.append(("copy",)))
        patch("verify", side_effect=lambda recipe, entry, install: self.calls.append(("verify",)) or {})
        patch("write_stamp", side_effect=lambda install, host, raw, facts: self.calls.append(("stamp", facts)))
        patch("package", side_effect=lambda install, name, out: self.calls.append(("package", name)))
        patch("tool_version", side_effect=lambda tool, env: f"v:{tool}")
        # PATH قبل vcvarsall فيه /os، وما بعده (من بيئة الأدوات) فيه /vc قبله.
        self.os_tools = {"cmake", "ninja"}
        self.stack.enter_context(mock.patch.object(build_llvm.shutil, "which", side_effect=self.which))
        self.install_seen = None
        self.stack.enter_context(mock.patch.object(sys.stdout, "reconfigure", create=True))
        self.stack.enter_context(mock.patch.object(sys.stderr, "reconfigure", create=True))

    def which(self, tool: str, path: str | None = None) -> str | None:
        if path is None:
            return f"/os/{tool}" if tool in self.os_tools else None
        return f"/vc/{tool}" if path.startswith("/vc") else f"/os/{tool}"

    def run_command(self, command, env, deadline=None) -> None:
        self.calls.append(("run", command, deadline))
        self.envs.append(env)
        if command[-1] == self.fail_on:
            build_llvm.fail("فشل")
        if command[-1] == "install":
            version = build_llvm.load_recipe()[0]["llvm"]["version"]
            self.install_seen = sorted(p.name for p in (self.work / f"sad-llvm-{version}").glob("*")) \
                if (self.work / f"sad-llvm-{version}").exists() else None

    def main(self, *args: str) -> None:
        with mock.patch.object(sys, "argv", ["build_llvm.py", *args]):
            build_llvm.main()

    def test_existing_install_needs_force(self) -> None:
        version = build_llvm.load_recipe()[0]["llvm"]["version"]
        (self.work / f"sad-llvm-{version}").mkdir(parents=True)
        self.fails(self.main, "--host", "linux-x64", "--work", str(self.work), want="--force")
        self.assertEqual(self.calls, [], "نزّل قبل أن يرفض")

    def test_order_and_deadline(self) -> None:
        started = build_llvm.time.monotonic()
        self.main("--host", "linux-x64", "--work", str(self.work), "--deadline-minutes", "5",
                  "--jobs", "3", "--package", str(self.tmp / "dist"))
        kinds = [c[0] for c in self.calls]
        # الفحصُ بعد التنزيل والفكّ وقبل cmake، والختمُ بعد التحقّق، والحزمُ بعد الختم.
        self.assertEqual(kinds, ["fetch", "fetch", "check_bootstrap", "run", "run", "run", "copy", "verify",
                                 "stamp", "package"])
        cmake, build, install = [c for c in self.calls if c[0] == "run"]
        self.assertEqual(cmake[1][0], "/os/cmake")
        self.assertIn("-DCMAKE_MAKE_PROGRAM=/os/ninja", cmake[1])
        self.assertIsNone(cmake[2])
        self.assertEqual(build[1][:2], ["/os/ninja", "-C"])
        self.assertEqual(build[1][-2:], ["-j", "3"])
        # المهلةُ بالدقائق: خمسُ دقائق من البدء.
        self.assertAlmostEqual(build[2] - started, 300, delta=30)
        self.assertEqual(install[1][-1], "install")
        self.assertEqual(install[2], build[2])
        stamp = [c for c in self.calls if c[0] == "stamp"][0]
        self.assertEqual(stamp[1], {"cmake": "v:/os/cmake", "ninja": "v:/os/ninja"})
        release = build_llvm.release_name(build_llvm.load_recipe()[0])
        self.assertEqual([c for c in self.calls if c[0] == "package"], [("package", f"sad-llvm-{release}-linux-x64")])

    def test_force_removes_old_install_before_install(self) -> None:
        version = build_llvm.load_recipe()[0]["llvm"]["version"]
        old = self.work / f"sad-llvm-{version}"
        old.mkdir(parents=True)
        (old / "stale").write_bytes(b"")
        self.main("--host", "linux-x64", "--work", str(self.work), "--force")
        self.assertIsNone(self.install_seen, "بقي التثبيتُ القديم حين ثُبّت الجديد")

    def test_windows_tools_before_vcvars(self) -> None:
        # vcvarsall يقدّم في PATH أدواتِ Visual Studio، والمثبَّتُ ما قبله.
        self.stack.enter_context(mock.patch.object(
            build_llvm, "msvc_environment", return_value=({"Path": "/vc/bin;/os/bin"}, {"msvc_tools": "14.52.1"})))
        self.main("--host", "windows-x64", "--work", str(self.work))
        cmake = [c for c in self.calls if c[0] == "run"][0]
        self.assertEqual(cmake[1][0], "/os/cmake")
        self.assertIn("-DCMAKE_MAKE_PROGRAM=/os/ninja", cmake[1])
        stamp = [c for c in self.calls if c[0] == "stamp"][0]
        self.assertEqual(stamp[1]["msvc_tools"], "14.52.1")

    def test_windows_tools_only_from_vcvars(self) -> None:
        # وإن لم يكونا قبله فممّا بعده.
        self.os_tools = set()
        self.stack.enter_context(mock.patch.object(
            build_llvm, "msvc_environment", return_value=({"Path": "/vc/bin"}, {})))
        self.main("--host", "windows-x64", "--work", str(self.work))
        cmake = [c for c in self.calls if c[0] == "run"][0]
        self.assertEqual(cmake[1][0], "/vc/cmake")

    def test_missing_tools_fail_before_download(self) -> None:
        with mock.patch.object(build_llvm.shutil, "which", side_effect=lambda tool, path=None: None):
            self.fails(self.main, "--host", "linux-x64", "--work", str(self.work), want="ninja")
        self.assertEqual(self.calls, [])

    # ── ccache ──
    def mac(self) -> None:
        self.stack.enter_context(mock.patch.object(
            build_llvm, "xcode_environment",
            return_value=({"PATH": "/os", "CCACHE_DISABLE": "1"}, {"xcode": "26.6", "xcode_build": "17F1", "macos_sdk": "26.5"})))
        self.ccache = Path("/w/ccache-1/ccache")
        self.stack.enter_context(mock.patch.object(
            build_llvm, "install_ccache", side_effect=lambda recipe, dl, work: self.calls.append(("ccache",)) or self.ccache))
        self.stats = self.stack.enter_context(mock.patch.object(build_llvm, "ccache_stats"))

    def test_ccache_build(self) -> None:
        self.mac()
        cache = self.tmp / "cache"
        self.main("--host", "macos-x64", "--work", str(self.work), "--ccache", str(cache))
        kinds = [c[0] for c in self.calls]
        # ccache قبل تنزيل المصدر، فيفشل في ثوانٍ إن خالف.
        self.assertEqual(kinds[:2], ["ccache", "fetch"])
        runs = [c[1] for c in self.calls if c[0] == "run"]
        cmake, zero, build, install = runs
        # لا يُضاف إلى أمر cmake إلّا المشغِّل: أوامرُ الترجمة نفسُها بـccache وبغيره.
        recipe = build_llvm.load_recipe()[0]
        plain = build_llvm.cmake_definitions(recipe, recipe["host"]["macos-x64"], None)
        self.assertEqual(cmake[cmake.index(plain[0]):], plain + build_llvm.ccache_definitions(self.ccache))
        self.assertEqual(zero, [str(self.ccache), "--zero-stats"])
        self.assertEqual(install[-1], "install")
        # والبيئةُ بإعداد السكربت وحده، في cmake وninja.
        for env in self.envs:
            self.assertEqual(env["CCACHE_CONFIGPATH"], str(self.work.resolve() / "ccache.conf"))
            self.assertNotIn("CCACHE_DISABLE", env)
        self.assertEqual(self.stats.call_count, 1)
        stamp = [c for c in self.calls if c[0] == "stamp"][0][1]
        self.assertEqual((stamp["ccache"], stamp["ccache_cache"]), (recipe["ccache"]["version"], "empty"))

    def test_ccache_restored_and_stats_after_failure(self) -> None:
        # الإحصاءُ يُطبع وإن فشل البناء، والختمُ يقول إنّ الذاكرة مستعادة.
        self.mac()
        cache = self.tmp / "cache"
        (cache / "0").mkdir(parents=True)
        self.fail_on = "install"
        self.fails(self.main, "--host", "macos-x64", "--work", str(self.work), "--ccache", str(cache), want="فشل")
        self.assertEqual(self.stats.call_count, 1)
        self.fail_on = None
        self.main("--host", "macos-x64", "--work", str(self.work), "--ccache", str(cache), "--force")
        stamp = [c for c in self.calls if c[0] == "stamp"][0][1]
        self.assertEqual(stamp["ccache_cache"], "restored")

    def test_ccache_cold_rejects_restored(self) -> None:
        # بناءُ النشر لا يقرأ ذاكرة: يرفضها قبل أيّ تنزيل. وذاكرةٌ فيها ccache.conf وحده فارغة.
        self.mac()
        cache = self.tmp / "cache"
        cache.mkdir()
        (cache / "ccache.conf").write_bytes(b"")
        (cache / "a").write_bytes(b"")
        self.fails(self.main, "--host", "macos-x64", "--work", str(self.work), "--ccache", str(cache),
                   "--ccache-cold", want="--ccache-cold")
        self.assertEqual(self.calls, [])
        (cache / "a").unlink()
        self.main("--host", "macos-x64", "--work", str(self.work), "--ccache", str(cache), "--ccache-cold")
        stamp = [c for c in self.calls if c[0] == "stamp"][0][1]
        self.assertEqual(stamp["ccache_cache"], "empty")

    def test_ccache_cold_needs_ccache(self) -> None:
        with self.assertRaises(SystemExit) as caught:
            self.main("--host", "macos-x64", "--work", str(self.work), "--ccache-cold")
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("--ccache-cold مع --ccache", self.err.getvalue())

    def test_ccache_other_host_rejected(self) -> None:
        self.fails(self.main, "--host", "linux-x64", "--work", str(self.work), "--ccache", str(self.tmp / "c"),
                   want="[ccache].hosts")
        self.assertEqual(self.calls, [])

    def test_no_ccache_without_flag(self) -> None:
        # وبلا --ccache لا ccache على أيّ منصّة، ولو كانت في [ccache].
        self.mac()
        self.main("--host", "macos-x64", "--work", str(self.work))
        self.assertNotIn(("ccache",), self.calls)
        cmake = [c[1] for c in self.calls if c[0] == "run"][0]
        self.assertFalse([d for d in cmake if "LAUNCHER" in d])
        self.assertFalse(self.stats.called)
        stamp = [c for c in self.calls if c[0] == "stamp"][0][1]
        self.assertNotIn("ccache", stamp)

    def test_ccache_key_printed(self) -> None:
        # llvm.yml يأخذ المفتاحَ من stdout كلِّه (key=$(…))، فلا يُطبع فيه غيرُه: log الحقيقيُّ هنا لا المستبدَل.
        self.mac()
        self.stack.enter_context(mock.patch.object(build_llvm, "log", REAL_LOG))
        # ولا تُسأل أدواتُ منصّةٍ ليست في [ccache]: vcvarsall على Windows دقيقةٌ بلا فائدة، وقد يفشل.
        self.stack.enter_context(mock.patch.object(
            build_llvm, "msvc_environment", side_effect=AssertionError("سُئلت أدواتُ مايكروسوفت لمفتاحٍ لا يُطبع")))

        class Out(io.StringIO):
            def reconfigure(self, **kw) -> None:
                pass

        for host, want in (("macos-x64", True), ("linux-x64", False), ("windows-x64", False)):
            with self.subTest(host=host), contextlib.redirect_stdout(Out()) as out:
                self.main("--host", host, "--work", str(self.work), "--ccache-key")
                if want:
                    recipe = build_llvm.load_recipe()[0]
                    self.assertEqual(out.getvalue(), build_llvm.ccache_key(
                        recipe, host, {"xcode": "26.6", "xcode_build": "17F1", "macos_sdk": "26.5"}) + "\n")
                else:
                    self.assertEqual(out.getvalue(), "")
        self.assertEqual(self.calls, [], "--ccache-key لا يبني")
        self.assertFalse(self.work.exists(), "--ccache-key كتب في مجلّد العمل")

    def test_ccache_changes_only_launcher(self) -> None:
        # قرارُ المالك: أوامرُ البناء بـccache هي نفسُها بغيره، ويزيد أمرُ cmake المشغِّلَ وحده (ثلاثة تعريفاتٍ في
        # آخره)، ويُصفَّر الإحصاءُ قبل ninja. والبيئةُ نفسُها بلا CCACHE_* الموروث، ومعها CCACHE_CONFIGPATH وحده.
        self.mac()
        self.main("--host", "macos-x64", "--work", str(self.work), "--jobs", "3", "--deadline-minutes", "5")
        plain = [(c[1], c[2] is None) for c in self.calls if c[0] == "run"]
        plain_envs = self.envs
        self.calls, self.envs = [], []
        self.main("--host", "macos-x64", "--work", str(self.work), "--jobs", "3", "--deadline-minutes", "5",
                  "--force", "--ccache", str(self.tmp / "cache"))
        cached = [(c[1], c[2] is None) for c in self.calls if c[0] == "run"]
        launcher = build_llvm.ccache_definitions(self.ccache)
        self.assertEqual(cached, [(plain[0][0] + launcher, True), ([str(self.ccache), "--zero-stats"], True),
                                  *plain[1:]])
        drop = lambda env: {k: v for k, v in env.items() if not k.upper().startswith("CCACHE_")}
        for before, after in zip([plain_envs[0], plain_envs[0], *plain_envs[1:]], self.envs):
            self.assertEqual(drop(after), drop(before))
            self.assertEqual(set(after) - set(drop(after)), {"CCACHE_CONFIGPATH"})

class CheckSource(Temp):
    # فحصُ المصدر (--check-source): ما يُفكّ ويُضبط لكلّ منصّة، بلا تنزيلٍ ولا cmake (مستبدَلان).
    # وما يُسقط من التعريفات مكتوبٌ هنا باليد لا من HOST_ONLY_KEYS، فلا يمرّ الاختبارُ بما يغيّر الثابتَ نفسه.
    DROPPED = {
        # مترجمُ المنصّة وأدواتُها، من {bootstrap} أو من MSVC.
        "CMAKE_C_COMPILER", "CMAKE_CXX_COMPILER", "CMAKE_LINKER", "CMAKE_AR", "CMAKE_MT", "CMAKE_MSVC_RUNTIME_LIBRARY",
        # lld وlibc++ الرسميّتان، وليستا مع مترجم النظام.
        "LLVM_USE_LINKER", "LLVM_ENABLE_LIBCXX", "LLVM_STATIC_LINK_CXX_STDLIB", "CMAKE_CXX_STANDARD_LIBRARIES",
        # هويّةُ المنصّة: Apple، والثلاثيّات، ومكتبةُ LLVM-C على Windows.
        "CMAKE_OSX_ARCHITECTURES", "CMAKE_OSX_DEPLOYMENT_TARGET", "LLVM_HOST_TRIPLE", "LLVM_DEFAULT_TARGET_TRIPLE",
        "LLVM_BUILD_LLVM_C_DYLIB",
    }
    # مجلّداتُ llvm-project 23.1.3 العليا كلُّها، يُسأل عنها المرشِّحان في test_same_subset_as_build.
    TOPS = ("bolt", "clang", "clang-tools-extra", "cmake", "compiler-rt", "cross-project-tests", "flang", "flang-rt",
            "libc", "libclc", "libcxx", "libcxxabi", "libsycl", "libunwind", "lld", "lldb", "llvm", "llvm-libgcc",
            "mlir", "offload", "openmp", "orc-rt", "polly", "runtimes", "third-party", "utils")

    @classmethod
    def setUpClass(cls) -> None:
        cls.recipe, _ = build_llvm.load_recipe()

    def values(self, host: str) -> dict:
        return {**self.recipe["cmake"], **self.recipe["host"][host].get("cmake", {})}

    def test_definitions_drop_host_only_keys(self) -> None:
        for host, entry in self.recipe["host"].items():
            with self.subTest(host=host):
                out = build_llvm.source_check_definitions(self.recipe, entry)
                # يسقط ما يخصّ المنصّة وحده، ويبقى كلُّ ما سواه بقيمته كما في الوصفة، ومعه الأهداف.
                want = [f"-D{k}={v}" for k, v in self.values(host).items() if k not in self.DROPPED]
                want.append("-DLLVM_TARGETS_TO_BUILD=" + ";".join(self.recipe["llvm"]["targets"]))
                self.assertEqual(sorted(out), sorted(want))
                self.assertFalse([d for d in out if "{bootstrap}" in d], out)

    def test_runtimes_definitions(self) -> None:
        out = build_llvm.source_check_definitions(self.recipe, self.recipe["host"]["macos-x64"], runtimes=True)
        want = [f"-D{k}={v}" for k, v in self.values("macos-x64").items()
                if k in ("CMAKE_BUILD_TYPE", "LLVM_ENABLE_RUNTIMES") or k.startswith("COMPILER_RT_")]
        self.assertEqual(sorted(out), sorted(want))
        self.assertIn("-DLLVM_ENABLE_RUNTIMES=compiler-rt", out)
        self.assertIn("-DCOMPILER_RT_SANITIZERS_TO_BUILD=asan", out)

    def run_check(self, tools=("cmake", "ninja"), undeclared=()) -> list:
        calls = []
        patch = lambda name, **kw: self.stack.enter_context(mock.patch.object(build_llvm, name, **kw))
        patch("fetch", side_effect=lambda url, sha, d: calls.append(("fetch", url)) or d / "llvm-project-x.src.tar.xz")
        # ويُسجَّل أكان مجلّدُ الفكّ موجودًا حين يُفكّ: extract يأخذ الموجودَ كما هو.
        patch("extract", side_effect=lambda archive, parent, keep, root_name=None:
              calls.append(("extract", parent, keep, parent.exists())) or parent / "root")

        def quiet(command: list) -> None:
            calls.append(("run", command))
            # ضبطُ CMake يكتب CMakeCache.txt، وفيه كلُّ -D: ما أعلنه المشروعُ خيارًا BOOL، وما في undeclared
            # UNINITIALIZED كما يكتبه CMake لاسمٍ لا يعلنه.
            if command[0] == "/os/cmake":
                build = Path(command[command.index("-B") + 1])
                build.mkdir(parents=True, exist_ok=True)
                pairs = [d[2:].split("=", 1) for d in command if d.startswith("-D")]
                lines = [f"{k}:{'UNINITIALIZED' if k in undeclared else 'BOOL'}={v}" for k, v in pairs]
                (build / "CMakeCache.txt").write_bytes("\n".join(lines).encode("utf-8"))
        patch("run_quiet", side_effect=quiet)
        self.stack.enter_context(mock.patch.object(
            build_llvm.shutil, "which", side_effect=lambda tool, path=None: f"/os/{tool}" if tool in tools else None))
        build_llvm.check_source(self.recipe, self.tmp)
        return calls

    def test_order(self) -> None:
        # بقايا تشغيلٍ سابق: فكٌّ بمرشِّحٍ أقدم (بلا libc مثلًا)، ومجلّدا بناءٍ فيهما CMakeCache لمصدرٍ آخر.
        for stale in ("src-llvm", "build-linux-x64", "build-macos-x64-runtimes"):
            (self.tmp / stale).mkdir()
            (self.tmp / stale / "stale").write_bytes(b"")
        calls = self.run_check()
        self.assertEqual(calls[0][0], "fetch")
        extracts = [c for c in calls if c[0] == "extract"]
        # مجموعتان من المصدر: llvm وحده (خمسُ منصّات)، وما يبنيه macOS على Intel. وكلٌّ يُفكّ في مجلّدٍ خالٍ.
        self.assertEqual(len(extracts), 2)
        self.assertEqual([e[3] for e in extracts], [False, False], "فُكّ فوق فكٍّ أقدم")
        tree = {e[1] / "root": e[2] for e in extracts}
        runs = [c[1] for c in calls if c[0] == "run"]
        configures = {r[r.index("-B") + 1]: r for r in runs if r[0] == "/os/cmake"}
        self.assertEqual(len(configures), len(build_llvm.HOSTS) + 1, "ومعها ضبطُ runtimes/ لـmacos-x64")
        for r in configures.values():
            self.assertIn("-DCMAKE_MAKE_PROGRAM=/os/ninja", r)
        for host in build_llvm.HOSTS:
            with self.subTest(host=host):
                build = str(self.tmp / f"build-{host}")
                r = configures[build]
                # يُضبط llvm/ من الفكّ الذي يطابق مشاريعَ المنصّة، بتعريفاتها هي.
                src = Path(r[r.index("-S") + 1])
                self.assertEqual(src.name, "llvm")
                keep = tree[src.parent]
                self.assertEqual(keep("clang/lib/x.cpp"), "clang" in self.values(host)["LLVM_ENABLE_PROJECTS"])
                self.assertTrue(keep("libc/shared/math.h"))
                self.assertEqual(r[r.index("-B") + 3:],
                                 build_llvm.source_check_definitions(self.recipe, self.recipe["host"][host]))
                # ثمّ ninja -n لـall وinstall في مجلّد بنائها، بعد ضبطه.
                for target in ("all", "install"):
                    dry = ["/os/ninja", "-C", build, "-n", target]
                    self.assertIn(dry, runs)
                    self.assertGreater(runs.index(dry), runs.index(r))
        self.assertEqual(sum(1 for r in runs if "-n" in r), 2 * len(build_llvm.HOSTS))
        # وruntimes/ وحده لـmacos-x64: من فكّه، في مجلّدٍ غير مجلّد llvm/، بتعريفات runtimes/.
        r = configures[str(self.tmp / "build-macos-x64-runtimes")]
        src = Path(r[r.index("-S") + 1])
        self.assertEqual(src.name, "runtimes")
        self.assertTrue(tree[src.parent]("compiler-rt/lib/x.c"))
        self.assertEqual(r[r.index("-B") + 3:],
                         build_llvm.source_check_definitions(self.recipe, self.recipe["host"]["macos-x64"], True))
        # llvm-tblgen مرّةً، في مجلّد بناءٍ ضُبط قبله.
        tblgen = [r for r in runs if r[-1] == "llvm-tblgen"]
        self.assertEqual(len(tblgen), 1)
        self.assertIn(tblgen[0][2], configures)
        self.assertGreater(runs.index(tblgen[0]), runs.index(configures[tblgen[0][2]]))
        for stale in ("build-linux-x64", "build-macos-x64-runtimes"):
            self.assertFalse((self.tmp / stale / "stale").exists(), stale)

    def test_same_subset_as_build(self) -> None:
        # الفحصُ يفكّ لكلّ منصّةٍ ما يفكّه بناؤها نفسُه (main): يُسأل المرشِّحان عن كلّ مجلّدٍ أعلى وما تحته.
        checked = {e[1].name: e[2] for e in self.run_check() if e[0] == "extract"}
        probes = [f"{top}/{rel}" for top in self.TOPS
                  for rel in ("CMakeLists.txt", "include/x.h", "lib/x.cpp", "test/x.ll", "test/CMakeLists.txt")]
        source = self.recipe["llvm"]["source_url"].rsplit("/", 1)[1]
        for host in build_llvm.HOSTS:
            with self.subTest(host=host), contextlib.ExitStack() as stack:
                built = []
                patch = lambda name, **kw: stack.enter_context(mock.patch.object(build_llvm, name, **kw))
                patch("fetch", side_effect=lambda url, sha, d: d / url.rsplit("/", 1)[1])
                patch("extract", side_effect=lambda archive, parent, keep, root_name=None:
                      built.append((archive.name, keep)) or parent / "root")
                for name in ("check_bootstrap", "run", "copy_from_bootstrap", "write_stamp"):
                    patch(name)
                patch("verify", return_value={})
                patch("tool_version", return_value="v")
                patch("msvc_environment", return_value=({}, {}))
                patch("xcode_environment", return_value=({}, {}))
                stack.enter_context(mock.patch.object(build_llvm.shutil, "which", return_value="/os/tool"))
                stack.enter_context(mock.patch.object(sys.stdout, "reconfigure", create=True))
                stack.enter_context(mock.patch.object(sys.stderr, "reconfigure", create=True))
                stack.enter_context(mock.patch.object(
                    sys, "argv", ["build_llvm.py", "--host", host, "--work", str(self.tmp / f"w-{host}")]))
                build_llvm.main()
                [keep] = [k for name, k in built if name == source]
                mine = checked["src-" + ("+".join(sorted(build_llvm.source_projects(self.values(host)))) or "llvm")]
                self.assertEqual([p for p in probes if keep(p)], [p for p in probes if mine(p)])

    def test_no_launcher(self) -> None:
        # فحصُ المصدر بلا ccache.
        runs = [c[1] for c in self.run_check() if c[0] == "run"]
        self.assertFalse([d for r in runs for d in r if "LAUNCHER" in d])

    def test_undeclared_toggle_fails(self) -> None:
        # مفتاحُ أداةٍ لا يعلنه CMake (اسمٌ خاطئ أو مجلّدٌ حُذف) يوقف الفحصَ ويُسمّى مع منصّته، بعد ضبطها وقبل ninja -n.
        with self.assertRaises(SystemExit):
            self.run_check(undeclared={"CLANG_TOOL_LIBCLANG_BUILD"})
        self.assertIn("وصفة macos-x64", self.err.getvalue())
        self.assertIn("CLANG_TOOL_LIBCLANG_BUILD", self.err.getvalue())
        last = build_llvm.run_quiet.call_args_list[-1][0][0]
        self.assertEqual(last[0], "/os/cmake")
        self.assertEqual(last[last.index("-B") + 1], str(self.tmp / "build-macos-x64"))

    def test_shared_toggle_checked_on_first_host(self) -> None:
        # ومفتاحُ llvm-exegesis المشترك يُفحص من أوّل منصّة.
        with self.assertRaises(SystemExit):
            self.run_check(undeclared={"LLVM_TOOL_LLVM_EXEGESIS_BUILD"})
        self.assertIn(f"وصفة {build_llvm.HOSTS[0]}", self.err.getvalue())

    def test_missing_tools_fail_before_download(self) -> None:
        with self.assertRaises(SystemExit):
            self.run_check(tools=("cmake",))
        self.assertIn("ninja", self.err.getvalue())
        self.assertFalse(build_llvm.fetch.called)

    def test_command_line(self) -> None:
        self.stack.enter_context(mock.patch.object(sys.stdout, "reconfigure", create=True))
        self.stack.enter_context(mock.patch.object(sys.stderr, "reconfigure", create=True))
        checked = self.stack.enter_context(mock.patch.object(build_llvm, "check_source"))
        with mock.patch.object(sys, "argv", ["build_llvm.py", "--check-source", "--work", str(self.tmp)]):
            build_llvm.main()
        self.assertEqual(checked.call_args[0][1], self.tmp.resolve())
        # وبلا --check-source فـ--host مطلوب.
        with mock.patch.object(sys, "argv", ["build_llvm.py", "--work", str(self.tmp)]), \
             self.assertRaises(SystemExit) as caught:
            build_llvm.main()
        self.assertEqual(caught.exception.code, 2)
        # ورسالتُه نفسُها، لا أيُّ خطأٍ من argparse برمز ٢.
        self.assertIn("--host مطلوب", self.err.getvalue())

    def test_check_source_rejects_host(self) -> None:
        # و--check-source يفحص المنصّاتِ كلَّها، فـ--host معه خطأٌ لا يُتجاهل، قبل أيّ فحص.
        # والرسالةُ مطلوبة، فلا يمرّ الاختبارُ بأيّ خطأٍ آخرَ من argparse رمزُه ٢ (كمنصّةٍ حُذفت من HOSTS).
        self.stack.enter_context(mock.patch.object(sys.stdout, "reconfigure", create=True))
        self.stack.enter_context(mock.patch.object(sys.stderr, "reconfigure", create=True))
        checked = self.stack.enter_context(mock.patch.object(build_llvm, "check_source"))
        with mock.patch.object(sys, "argv", ["build_llvm.py", "--check-source", "--host", "linux-x64",
                                             "--work", str(self.tmp)]), \
             self.assertRaises(SystemExit) as caught:
            build_llvm.main()
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("فلا يُعطى --host", self.err.getvalue())
        self.assertFalse(checked.called)


class RunQuiet(Temp):
    # run_quiet بعمليّةٍ حقيقيّة، بمفسّر الاختبار نفسه فيعمل على المنصّات الستّ: صامتٌ إن نجحت، وإن فشلت
    # فآخرُ ٦٠ سطرًا من خرجها وفيها stderr، ثمّ خروجٌ برمز ١. والخرجُ بالإنجليزيّة، فلا تعنيه ترميزاتُ Windows.
    def test_success_is_silent(self) -> None:
        build_llvm.run_quiet([sys.executable, "-c", "print('noise')"])
        self.assertEqual(self.err.getvalue(), "")

    def test_failure_prints_tail(self) -> None:
        code = ("import sys\nfor i in range(100): print(f'line{i}')\n"
                "sys.stdout.flush()\nprint('boom', file=sys.stderr)\nsys.exit(3)")
        self.fails(build_llvm.run_quiet, [sys.executable, "-c", code], want="3")
        lines = self.err.getvalue().splitlines()
        self.assertIn("boom", lines)
        self.assertIn("line99", lines)
        self.assertNotIn("line10", lines)


class GitRepo(Temp):
    # مستودعُ git مؤقّتٌ معزول: بلا متغيّرات GIT_* من البيئة (فلا يكتب في مستودعٍ آخر إن شُغّل من خطّاف)،
    # وبلا إعدادات المستخدم والنظام وخطّافاتهما وقوالبهما، ولو كان git أقدمَ من GIT_CONFIG_GLOBAL.
    def setUp(self) -> None:
        super().setUp()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        home = self.tmp / "home"
        home.mkdir()
        empty = self.tmp / "gitconfig"
        empty.write_bytes(b"")
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(empty), GIT_TERMINAL_PROMPT="0",
                   HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"))
        self.stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
        self.git("init", "-q", "--template=")

    def git(self, *args: str, cwd: Path | None = None) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                        "-c", "core.autocrlf=false", "-c", "core.hooksPath=", *args],
                       cwd=cwd or self.repo, check=True, capture_output=True)

    def write(self, rel: str, data: bytes) -> None:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def commit(self, recipe: bytes | None = None, files: dict[str, bytes] | None = None) -> None:
        if recipe is not None:
            self.write(ci_decide.RECIPE_FILE, recipe)
        for rel, data in (files or {}).items():
            self.write(rel, data)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x", "--allow-empty")


class SameRecipe(GitRepo):
    # ci_decide.py يسأل: هل غيّر الطلبُ الوصفةَ بلا [package]؟
    def same(self, base: str, head: str) -> bool:
        return build_llvm.same_recipe(base, head, cwd=self.repo)

    def test_package_only_is_same(self) -> None:
        self.commit(b"[llvm]\nversion = \"1\"\n\n[package]\n")
        self.commit(b"[llvm]\nversion = \"1\"\n\n[package]\nlinux-x64 = \"" + b"a" * 64 + b"\"\n")
        self.assertTrue(self.same("HEAD^1", "HEAD"))
        self.commit(b"[llvm]\nversion = \"2\"\n\n[package]\n")
        self.assertFalse(self.same("HEAD^1", "HEAD"))
        # لا إيداعَ بهذا الاسم: قد تغيّرت، فيُبنى. وإن تعذّرت القراءةُ في الطرفين فكذلك.
        self.assertFalse(self.same("HEAD~9", "HEAD"))
        self.assertFalse(self.same("nope1", "nope2"))


PR = {"EVENT": "pull_request", "ACTION": "synchronize", "LABEL": "", "LABELED": "true"}
DISPATCH = {"EVENT": "workflow_dispatch", "HOSTS": "all", "PUBLISH": "false", "REF": "refs/heads/x"}


class DecideChanges(unittest.TestCase):
    # جدولُ حالات قرار llvm.yml: ما الذي يُبنى، ومتى يأخذ الحكمُ حكمًا سابقًا.
    def decide(self, env: dict, files=(), same=False) -> dict:
        return ci_decide.decide_changes(env, list(files), same)

    def test_relevant(self) -> None:
        for path in ("tools/llvm_build/build_llvm.py", "tools/llvm_build/llvm_build.toml",
                     "tools/llvm_build/hosts_matrix.py", ".github/workflows/llvm.yml",
                     "tools/llvm_build/رقعة.patch"):
            self.assertTrue(ci_decide.relevant(path), path)
        # ما لا يغيّر الحزمة: الاختبارات، وسكربتُ التنزيل، وهذا القرارُ نفسُه.
        for path in ("tools/llvm_build/test_build_llvm.py", "tools/llvm_build/fetch_llvm.py",
                     "tools/llvm_build/ci_decide.py", ".github/workflows/gate.yml", "README.md",
                     "tools/llvm_build_x/a", ".github/workflows/llvm.yml.bak", "x/tools/llvm_build/a"):
            self.assertFalse(ci_decide.relevant(path), path)
        # والاختبارُ ملفٌّ في المجلّد نفسِه، لا ما في مجلّدٍ تحته.
        self.assertTrue(ci_decide.relevant("tools/llvm_build/sub/test_x.py"))
        self.assertTrue(ci_decide.relevant("tools/llvm_build/test_x.pyc.txt"))

    def test_pull_request(self) -> None:
        cases = [
            # (الملفّات، الوصفةُ نفسها بلا [package]، الحدث، المتوقَّع recipe/build/reuse)
            (["README.md"], False, PR, ("false", "false", "false")),
            (["tools/llvm_build/test_build_llvm.py", "tools/llvm_build/fetch_llvm.py",
              "tools/llvm_build/ci_decide.py"], False, PR, ("false", "false", "false")),
            ([ci_decide.RECIPE_FILE], True, PR, ("false", "false", "false")),
            ([ci_decide.RECIPE_FILE], False, PR, ("true", "true", "false")),
            ([ci_decide.RECIPE_FILE, "tools/llvm_build/build_llvm.py"], True, PR, ("true", "true", "false")),
            (["tools/llvm_build/build_llvm.py"], False, {**PR, "LABELED": "false"}, ("true", "false", "false")),
            (["tools/llvm_build/build_llvm.py"], False, {**PR, "ACTION": "labeled", "LABEL": "llvm-build"},
             ("true", "true", "false")),
            (["tools/llvm_build/build_llvm.py"], False, {**PR, "ACTION": "labeled", "LABEL": "docs"},
             ("true", "false", "true")),
            (["tools/llvm_build/build_llvm.py"], False, {**PR, "ACTION": "unlabeled", "LABEL": "llvm-build",
                                                          "LABELED": "false"}, ("true", "false", "true")),
            (["tools/llvm_build/build_llvm.py"], False, {**PR, "ACTION": "unlabeled", "LABEL": "docs"},
             ("true", "false", "true")),
        ]
        for files, same, env, want in cases:
            with self.subTest(files=files, same=same, env=env):
                out = self.decide(env, files, same)
                self.assertEqual((out["recipe"], out["build"], out["reuse"]), want)
                self.assertEqual(out["full"], "true")

    def test_dispatch(self) -> None:
        for hosts in ("all", " all ", "linux-x64,linux-arm64,windows-x64,windows-arm64,macos-x64,macos-arm64"):
            with self.subTest(hosts=hosts):
                out = self.decide({**DISPATCH, "HOSTS": hosts})
                self.assertEqual((out["recipe"], out["build"], out["reuse"], out["full"]),
                                 ("true", "true", "false", "true"))
        partial = self.decide({**DISPATCH, "HOSTS": "macos-x64"})
        self.assertEqual((partial["build"], partial["reuse"], partial["full"]), ("true", "false", "false"))
        self.assertEqual(self.decide({**DISPATCH, "PUBLISH": "true", "REF": "refs/heads/main"})["full"], "true")

    def test_dispatch_refused(self) -> None:
        for env in ({**DISPATCH, "HOSTS": ""}, {**DISPATCH, "HOSTS": "  "}, {**DISPATCH, "HOSTS": "freebsd"},
                    {**DISPATCH, "PUBLISH": "true"},
                    {**DISPATCH, "PUBLISH": "true", "REF": "refs/heads/main", "HOSTS": "linux-x64"},
                    {"EVENT": "push"}):
            with self.subTest(env=env), self.assertRaises(ci_decide.Refused):
                self.decide(env)


class DecideVerdict(unittest.TestCase):
    BUILT = {"CHANGES": "success", "RECIPE": "true", "BUILD": "true", "REUSE": "false", "FULL": "true",
             "DIGEST": "d1", "PREFLIGHT": "success", "SOURCE": "success", "BUILT": "success"}

    def test_cases(self) -> None:
        cases = [
            # (البيئة، الأحكامُ السابقة، المتوقَّع: ينجح؟ ويكتب البصمة؟)
            ({**self.BUILT, "CHANGES": "failure"}, [], (False, False)),
            ({**self.BUILT, "CHANGES": "cancelled", "RECIPE": ""}, [], (False, False)),
            # مخرجٌ فارغٌ أو غريب لا يُفهم «لم تتغيّر الوصفة».
            ({**self.BUILT, "RECIPE": ""}, [], (False, False)),
            ({**self.BUILT, "RECIPE": "False"}, [], (False, False)),
            ({**self.BUILT, "RECIPE": "false", "BUILD": "false"}, [], (True, False)),
            (self.BUILT, [], (True, True)),
            ({**self.BUILT, "DIGEST": ""}, [], (False, False)),
            ({**self.BUILT, "BUILD": "false"}, [], (False, False)),
            ({**self.BUILT, "BUILT": "failure"}, [], (False, False)),
            ({**self.BUILT, "BUILT": "skipped"}, [], (False, False)),
            ({**self.BUILT, "PREFLIGHT": "failure", "BUILT": "skipped"}, [], (False, False)),
            ({**self.BUILT, "PREFLIGHT": "skipped"}, [], (False, False)),
            # فحصُ المصدر فشل فتُخطّي البناء، أو غاب مخرجُه.
            ({**self.BUILT, "SOURCE": "failure", "BUILT": "skipped"}, [], (False, False)),
            ({**self.BUILT, "SOURCE": ""}, [], (False, False)),
            ({**self.BUILT, "BUILT": "cancelled"}, [], (False, False)),
            # يأخذ حكمًا سابقًا ببصمة الوصفة نفسها وحدها، ويكتبها على فحصه فيأخذها من بعده.
            ({**self.BUILT, "REUSE": "true", "BUILD": "false"}, ["d1"], (True, True)),
            ({**self.BUILT, "REUSE": "true", "BUILD": "false"}, ["d0", "d1"], (True, True)),
            ({**self.BUILT, "REUSE": "true", "BUILD": "false"}, ["d0"], (False, False)),
            ({**self.BUILT, "REUSE": "true", "BUILD": "false"}, [], (False, False)),
            # القياسُ لبعض المنصّات ينجح بنجاح بنائه، ولا يكتب بصمةً لم تُبنَ على المنصّات الستّ.
            ({**self.BUILT, "FULL": "false"}, [], (True, False)),
            ({**self.BUILT, "FULL": "false", "BUILT": "failure"}, [], (False, False)),
            # ومخرجُ full فارغٌ أو غريب لا يُفهم «المنصّاتُ الستّ» ولا «قياس»: فيفشل، باسم الحكم في طلب الدمج
            # وباسم القياس في التشغيل اليدويّ.
            ({**self.BUILT, "FULL": ""}, [], (False, False)),
            ({**self.BUILT, "FULL": "True"}, [], (False, False)),
            ({**self.BUILT, "FULL": "", "REUSE": "true", "BUILD": "false"}, ["d1"], (False, False)),
        ]
        for env, prior, want in cases:
            with self.subTest(env=env, prior=prior):
                ok, message, notice = ci_decide.decide_verdict(env, prior)
                self.assertEqual((ok, notice), want, message)
                self.assertTrue(message)


class PriorDigests(unittest.TestCase):
    # ما يُقرأ من GitHub: الأحكامُ الناجحة كلُّها (filter=all) من GitHub Actions وحده، من تشغيلٍ لـllvm.yml وحده،
    # ثمّ ملاحظاتُها. والدفعُ السابق لا يُسأل عنه إلّا إن لم يتغيّر بينه وبين الرأس ما يقدر أن يزوّر حكمًا.
    URL = "https://github.com/o/r/actions/runs/{}/job/9"
    NOTES = {"11": [f"{ci_decide.NOTICE} d1", "other", f"{ci_decide.NOTICE}x d9", f"x {ci_decide.NOTICE}"],
             "12": [f"{ci_decide.NOTICE} d2 x"], "13": [f"{ci_decide.NOTICE} evil"],
             "21": [f"{ci_decide.NOTICE} d3"]}
    # تشغيلُ الفحص 13 لسير عملٍ آخرَ فيه عملٌ باسم «llvm (verdict)».
    PATHS = {"101": ".github/workflows/llvm.yml", "102": ".github/workflows/llvm.yml@refs/pull/1/merge",
             "103": ".github/workflows/evil.yml", "201": ".github/workflows/llvm.yml"}

    def fake(self, compare: list[str]):
        calls = []

        def answer(*args):
            calls.append(args)
            query = args[0]
            if "/commits/abc/" in query:
                return [f"11 {self.URL.format(101)}", f"12 {self.URL.format(102)}", f"13 {self.URL.format(103)}",
                        "14 https://example.com/no-run"]
            if "/commits/def/" in query:
                return [f"21 {self.URL.format(201)}"]
            if "/compare/" in query:
                return compare
            if "/actions/runs/" in query:
                return [self.PATHS[query.rsplit("/", 1)[1]]]
            return self.NOTES[query.split("/check-runs/")[1].split("/")[0]]

        return calls, answer

    def test_reads_notices_of_successful_runs(self) -> None:
        calls, answer = self.fake(["ahead", "1", "README.md"])
        with mock.patch.object(ci_decide, "gh_lines", side_effect=answer):
            self.assertEqual(ci_decide.prior_digests("o/r", ["abc", "def"]), ["d1", "d3"])
        query = calls[0]
        self.assertTrue(query[0].startswith("repos/o/r/commits/abc/check-runs?"), query[0])
        for part in ("check_name=llvm%20(verdict)", "status=completed", "filter=all"):
            self.assertIn(part, query[0])
        self.assertIn("--paginate", query)
        self.assertIn('.conclusion == "success"', query[-1])
        self.assertIn(f'.app.slug == "{ci_decide.ACTIONS_APP}"', query[-1])
        self.assertIn(".details_url", query[-1])
        self.assertEqual(calls[1], ("repos/o/r/actions/runs/101", "--jq", ".path"))
        notes_call = calls[2]
        self.assertEqual(notes_call[0], "repos/o/r/check-runs/11/annotations?per_page=100")
        self.assertIn("--paginate", notes_call)
        self.assertEqual(notes_call[-1], ".[] | .message")
        # ولم يُسأل عن ملاحظات فحص سير العمل الآخر.
        self.assertNotIn("repos/o/r/check-runs/13/annotations?per_page=100", [c[0] for c in calls])
        compare = [c for c in calls if "/compare/" in c[0]]
        self.assertEqual(compare[0][0], "repos/o/r/compare/def...abc")

    def test_before_rejected_when_unsafe(self) -> None:
        # إيداعٌ أضاف سيرَ عملٍ يزوّر الحكم ثمّ إيداعٌ حذفه: الملفُّ في الفرق، فلا يُؤخذ حكمُ الدفع السابق.
        for compare in (["ahead", "1", ".github/workflows/evil.yml"],
                        ["ahead", "1", "tools/llvm_build/ci_decide.py"],
                        ["ahead", "1", "tools/llvm_build/hashlib.py"],
                        ["diverged", "0"], ["ahead", "300"] + ["x"] * 300, ["ahead", "2", "a"], []):
            with self.subTest(compare=compare[:3]):
                calls, answer = self.fake(compare)
                out = io.StringIO()
                with mock.patch.object(ci_decide, "gh_lines", side_effect=answer), contextlib.redirect_stdout(out):
                    self.assertEqual(ci_decide.prior_digests("o/r", ["abc", "def"]), ["d1"])
                self.assertIn("لا يُؤخذ حكمُ def", out.getvalue())

    def test_unsafe_between(self) -> None:
        for path in (".github/workflows/x.yml", ".github/CODEOWNERS", "tools/llvm_build/ci_decide.py",
                     "tools/llvm_build/build_llvm.py", "tools/llvm_build/json.py"):
            self.assertTrue(ci_decide.unsafe_between(path), path)
        for path in ("README.md", "tools/llvm_build/test_build_llvm.py", "tools/llvm_build/fetch_llvm.py", "src/x.rs"):
            self.assertFalse(ci_decide.unsafe_between(path), path)

    def test_missing_gh_is_refused(self) -> None:
        # لا gh على الجهاز: تعذّرٌ يُحذَّر منه، لا تتبّعُ خطأٍ يُسقط عمل changes.
        with mock.patch.object(ci_decide.subprocess, "run", side_effect=FileNotFoundError("gh")), \
             self.assertRaises(ci_decide.Refused):
            ci_decide.gh_lines("repos/o/r")

    def test_prior_shas(self) -> None:
        self.assertEqual(ci_decide.prior_shas({"SHA": "a", "BEFORE": "b"}), ["a", "b"])
        # أوّلُ دفعٍ إلى فرعٍ جديد: before أصفار.
        self.assertEqual(ci_decide.prior_shas({"SHA": "a", "BEFORE": "0" * 40}), ["a"])
        self.assertEqual(ci_decide.prior_shas({}), [])


class CiDecideMain(Temp):
    # main() في العمليّة نفسها، وما يسأل GitHub وgit مستبدَل.
    def setUp(self) -> None:
        super().setUp()
        self.stack.enter_context(mock.patch.object(sys.stdout, "reconfigure", create=True))
        self.stack.enter_context(mock.patch.object(sys.stderr, "reconfigure", create=True))

    class Out(io.StringIO):
        def reconfigure(self, **kw) -> None:
            pass

    def main(self, command: str, env: dict, prior=None) -> tuple[int, str]:
        out = self.Out()
        asked = []

        def fake_prior(repo, shas):
            asked.append((repo, shas))
            if isinstance(prior, Exception):
                raise prior
            return prior or []

        self.asked = asked
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "argv", ["ci_decide.py", command]), \
             mock.patch.object(ci_decide, "prior_digests", side_effect=fake_prior), \
             contextlib.redirect_stdout(out):
            try:
                ci_decide.main()
                code = 0
            except SystemExit as error:
                code = error.code
        return code, out.getvalue()

    def test_verdict_reuse(self) -> None:
        env = {**DecideVerdict.BUILT, "REUSE": "true", "BUILD": "false", "GH_REPO": "o/r", "SHA": "s", "BEFORE": "b"}
        code, out = self.main("verdict", env, ["d1"])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.asked, [("o/r", ["s", "b"])])
        self.assertIn(f"::notice title=llvm-recipe::{ci_decide.NOTICE} d1", out)
        code, out = self.main("verdict", env, ["d0"])
        self.assertEqual(code, 1)
        self.assertNotIn("::notice", out)
        self.assertIn("::error::", out)

    def test_verdict_reuse_without_repo_is_error(self) -> None:
        env = {**DecideVerdict.BUILT, "REUSE": "true", "BUILD": "false"}
        code, out = self.main("verdict", env)
        self.assertEqual(code, 1)
        self.assertIn("::error::", out)

    def test_verdict_does_not_ask_without_reuse(self) -> None:
        code, out = self.main("verdict", DecideVerdict.BUILT)
        self.assertEqual((code, self.asked), (0, []), out)
        # وسمٌ وُضع أو رُفع على طلبٍ لا يمسّ الوصفة: ينجح بلا سؤال، فلا يُفشله GitHub إن تعذّر.
        env = {**DecideVerdict.BUILT, "RECIPE": "false", "REUSE": "true", "BUILD": "false", "DIGEST": "",
               "GH_REPO": "o/r", "SHA": "s"}
        code, out = self.main("verdict", env, ci_decide.Refused("down"))
        self.assertEqual((code, self.asked), (0, []), out)

    def publish(self, gh, env: dict | None = None) -> tuple[int, str, list]:
        # النشرُ يسأل GitHub هل نُشر الإصدارُ باسمه، قبل البناء.
        calls = []

        answers = list(gh) if isinstance(gh, list) else [gh, gh]

        def fake_run(command, **kw):
            calls.append(command)
            answer = answers[len(calls) - 1]
            if isinstance(answer, Exception):
                raise answer
            return subprocess.CompletedProcess(command, answer[0], "", answer[1])

        env = env or {**DISPATCH, "PUBLISH": "true", "REF": "refs/heads/main", "GH_REPO": "o/r"}
        with mock.patch.object(ci_decide.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(ci_decide, "build_digest", return_value="d1"):
            code, out = self.main("changes", env)
        return code, out, calls

    def test_publish_refused_when_released(self) -> None:
        recipe, raw = build_llvm.load_recipe()
        recipe = {**recipe, "llvm": {**recipe["llvm"], "revision": 7}}
        tag = f"llvm-{recipe['llvm']['version']}-7"
        with mock.patch.object(build_llvm, "load_recipe", return_value=(recipe, raw)):
            code, out, calls = self.publish((0, ""))
        self.assertEqual(code, 1, out)
        self.assertIn(f"::error::الإصدار {tag} منشورٌ من قبل", out)
        self.assertIn("revision", out)
        self.assertEqual(calls, [["gh", "api", f"repos/o/r/releases/tags/{tag}", "--jq", ".url"]])

    def test_publish_refused_when_tag_left(self) -> None:
        # إصدارٌ حُذف وبقي وسمُه: اسمُه لا يُعاد، فيُرفض قبل البناء.
        tag = f"llvm-{build_llvm.release_name(build_llvm.load_recipe()[0])}"
        code, out, calls = self.publish([(1, "gh: Not Found (HTTP 404)"), (0, "")])
        self.assertEqual(code, 1, out)
        self.assertIn(f"::error::الإصدار {tag} منشورٌ من قبل أو بقي وسمُه", out)
        self.assertEqual(calls[1], ["gh", "api", f"repos/o/r/git/ref/tags/{tag}", "--jq", ".url"])

    def test_publish_when_not_released(self) -> None:
        code, out, calls = self.publish((1, "gh: Not Found (HTTP 404)"))
        self.assertEqual(code, 0, out)
        self.assertIn("build=true", out)
        self.assertEqual(len(calls), 2)

    def test_publish_refused_when_cannot_ask(self) -> None:
        # لا يُفهم عطلٌ غيرُ 404 «لم يُنشر».
        not_found = (1, "gh: Not Found (HTTP 404)")
        for gh in ((1, "gh: Bad credentials (HTTP 401)"), (1, "connection reset"), OSError("no gh"),
                   [not_found, (1, "gh: Bad credentials (HTTP 401)")], [not_found, OSError("no gh")]):
            with self.subTest(gh=gh):
                code, out, _ = self.publish(gh)
                self.assertEqual(code, 1, out)
                self.assertIn("::error::تعذّر", out)
        code, out, calls = self.publish((1, "gh: Not Found (HTTP 404)"),
                                        {**DISPATCH, "PUBLISH": "true", "REF": "refs/heads/main"})
        self.assertEqual((code, calls), (1, []), out)
        self.assertIn("::error::لا GH_REPO", out)

    def test_build_without_publish_does_not_ask(self) -> None:
        code, out, calls = self.publish((0, ""), {**DISPATCH, "GH_REPO": "o/r"})
        self.assertEqual((code, calls), (0, []), out)

    def changes(self, prior, **env: str) -> tuple[int, dict, str]:
        decision = self.tmp / "decision"
        decision.unlink(missing_ok=True)
        with mock.patch.object(ci_decide, "changed_files", return_value=["tools/llvm_build/build_llvm.py"]), \
             mock.patch.object(ci_decide, "build_digest", return_value="d1"), \
             mock.patch.object(ci_decide, "check_package") as check:
            code, out = self.main("changes", {**PR, "GH_REPO": "o/r", "SHA": "s", "BEFORE": "b", **env,
                                              "DECISION": str(decision)}, prior)
        # طلبٌ غيّر الوصفة: يُفحص [package] فيه بين أبيه الأوّل ورأسه، والتشغيلُ باليد لا يُفحص.
        pull_request = env.get("EVENT", PR["EVENT"]) == "pull_request"
        self.assertEqual(check.call_args_list, [mock.call("HEAD^1", "HEAD")] if pull_request else [])
        raw = decision.read_bytes() if decision.exists() else b""
        # ملفُّ المخرجات يُضاف إلى GITHUB_OUTPUT كما هو: key=value في كلّ سطرٍ بـLF، فلا يصير true «true\r».
        self.assertNotIn(b"\r", raw)
        values = dict(line.split("=", 1) for line in raw.decode("utf-8").split("\n") if line)
        return code, values, out

    def test_changes_reuses_same_recipe_instead_of_building(self) -> None:
        # دفعٌ لم يمسّ الوصفة، أو وسمٌ أُعيد: البصمةُ بُنيت من قبل، فلا تُعاد ستُّ ساعات.
        code, values, out = self.changes(["d1"])
        self.assertEqual(code, 0, out)
        self.assertEqual((values["build"], values["reuse"], values["digest"]), ("false", "true", "d1"))
        self.assertEqual(self.asked, [("o/r", ["s", "b"])])

    def test_changes_reuses_without_label(self) -> None:
        # بُني بالوسم، ثمّ رُفع الوسم، ثمّ دُفع ما لا يمسّ الوصفة: يأخذ حكمَ ما قبله، ولا يقول «ضع الوسم».
        code, values, out = self.changes(["d1"], LABELED="false")
        self.assertEqual((code, values["build"], values["reuse"]), (0, "false", "true"), out)
        self.assertEqual(self.asked, [("o/r", ["s", "b"])])
        code, values, out = self.changes(["d0"], LABELED="false")
        self.assertEqual((code, values["build"], values["reuse"]), (0, "false", "false"), out)

    def test_changes_no_label_github_unreachable(self) -> None:
        code, values, out = self.changes(ci_decide.Refused("down"), LABELED="false")
        self.assertEqual((code, values["build"], values["reuse"]), (0, "false", "false"), out)
        self.assertIn("::warning::", out)
        self.assertIn("ولا يُبنى", out)

    def test_changes_without_repo_or_sha_does_not_ask(self) -> None:
        for env in ({"GH_REPO": ""}, {"SHA": "", "BEFORE": ""}, {"SHA": "", "BEFORE": "0" * 40}):
            with self.subTest(env=env):
                code, values, out = self.changes(["d1"], **env)
                self.assertEqual((code, values["build"], values["reuse"], self.asked), (0, "true", "false", []))

    def test_label_event_asks_in_verdict_only(self) -> None:
        # وضعُ وسمٍ آخرَ أو رفعُ وسم: reuse من decide_changes، ويسأل الحكمُ وحده.
        code, values, out = self.changes(["d1"], ACTION="unlabeled", LABEL="llvm-build", LABELED="false")
        self.assertEqual((code, values["build"], values["reuse"], self.asked), (0, "false", "true", []), out)

    def test_dispatch_always_builds(self) -> None:
        # التشغيلُ اليدويّ يبني ما طُلب وإن بُنيت الوصفةُ من قبل، فالنشرُ يحتاج الحزم. وفي بيئته SHA وGH_REPO أيضًا.
        code, values, out = self.changes(["d1"], **DISPATCH)
        self.assertEqual((code, values["build"], values["reuse"], values["digest"]), (0, "true", "false", "d1"), out)
        self.assertEqual(self.asked, [])

    def test_changes_builds_new_recipe(self) -> None:
        code, values, out = self.changes(["d0"])
        self.assertEqual((code, values["build"], values["reuse"]), (0, "true", "false"))

    def test_changes_builds_when_github_unreachable(self) -> None:
        code, values, out = self.changes(ci_decide.Refused("down"))
        self.assertEqual((code, values["build"]), (0, "true"))
        self.assertIn("::warning::", out)
        # أوامرُ سير العمل في stdout، لا في ملفّ المخرجات.
        self.assertFalse(any(key.startswith("::") for key in values))


class CiDecideInRepo(GitRepo):
    # ci_decide.py كما يشغّله llvm.yml: في إيداع دمجٍ بأبٍ أوّل، والمخرجاتُ في ملفّ DECISION.
    def setUp(self) -> None:
        super().setUp()
        self.commit(b"[llvm]\nversion = \"1\"\n\n[package]\n",
                    {"tools/llvm_build/build_llvm.py": b"x = 1\n", ".github/workflows/llvm.yml": b"name: llvm\n"})

    def run_changes(self, cwd: Path | None = None, **env: str) -> tuple[subprocess.CompletedProcess, dict]:
        decision = self.tmp / "decision"
        decision.unlink(missing_ok=True)
        # بلا GH_REPO ولا SHA: فلا يُسأل GitHub حقًّا وإن كانا في بيئة الجهاز.
        result = subprocess.run([sys.executable, str(HERE / "ci_decide.py"), "changes"], cwd=cwd or self.repo,
                                capture_output=True, text=True, encoding="utf-8",
                                env={**os.environ, **PR, "LABELED": "false", "GH_REPO": "", "SHA": "",
                                     "BEFORE": "", **env, "DECISION": str(decision),
                                     "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"})
        values = dict(line.split("=", 1) for line in decision.read_text(encoding="utf-8").splitlines()) \
            if decision.exists() else {}
        return result, values

    def outputs(self, **env: str) -> dict:
        result, values = self.run_changes(**env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return values

    def test_package_only(self) -> None:
        self.commit(b"[llvm]\nversion = \"1\"\n\n[package]\nlinux-x64 = \"" + b"a" * 64 + b"\"\n")
        self.assertEqual(self.outputs(), {"recipe": "false", "build": "false", "reuse": "false", "full": "true",
                                          "digest": ""})

    def test_new_release_name_empties_package(self) -> None:
        # بصماتُ [package] لحزم اسم الإصدار الذي نُشر: طلبٌ يغيّر الاسمَ يُفرغه، وتغييرٌ لا يمسّ الاسمَ يُبقيها.
        sha = b"a" * 64
        published = b"[llvm]\nversion = \"1\"\nrevision = 1\n\n[package]\nlinux-x64 = \"" + sha + b"\"\n"
        self.commit(published)
        cases = {
            "comment": (b"# c\n" + published, 0),
            "bumped, emptied": (b"[llvm]\nversion = \"1\"\nrevision = 2\n\n[package]\n", 0),
            "new version, emptied": (b"[llvm]\nversion = \"2\"\nrevision = 1\n\n[package]\n", 0),
            "bumped, kept": (published.replace(b"revision = 1", b"revision = 2"), 1),
            "new version, kept": (published.replace(b"version = \"1\"", b"version = \"2\""), 1),
        }
        for case, (recipe, code) in cases.items():
            with self.subTest(case=case):
                self.commit(recipe)
                result, values = self.run_changes()
                self.assertEqual(result.returncode, code, result.stdout)
                if code:
                    self.assertIn("أفرغه", result.stdout)
                    self.assertIn("llvm-1-1", result.stdout)
                else:
                    self.assertEqual(values["recipe"], "true")
                self.git("reset", "-q", "--hard", "HEAD^1")
        # وتغييرُ [package] وحده يمرّ: ليس تغييرًا في الوصفة.
        self.commit(published.replace(sha, b"b" * 64))
        self.assertEqual(self.outputs()["recipe"], "false")

    def test_package_rule_edges(self) -> None:
        sha = b"a" * 64
        filled = b"[llvm]\nversion = \"1\"\nrevision = 1\n\n[package]\nlinux-x64 = \"" + sha + b"\"\n"
        empty = b"[llvm]\nversion = \"1\"\nrevision = 1\n\n[package]\n"
        # رأسٌ بوصفةٍ مكسورة، أو بلا وصفة: يُرفض برسالة، لا يمرّ ولا يفشل بخطأ Python.
        self.commit(b"[llvm\n")
        result, _ = self.run_changes()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("تعذّرت قراءةُ الوصفة", result.stdout)
        self.git("rm", "-q", ci_decide.RECIPE_FILE)
        self.git("commit", "-q", "-m", "x")
        result, _ = self.run_changes()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("لا وصفةَ في HEAD", result.stdout)
        # والأساسُ بلا وصفة، أو بوصفةٍ مكسورة: لا حزمَ منشورةً له. فبصماتٌ في الرأس تُرفض، وبلاها يمرّ.
        for base in (None, b"[llvm\n"):
            for head, code in ((filled, 1), (empty, 0)):
                with self.subTest(base=base, head=head[-20:]):
                    if base is not None:
                        self.commit(base)
                    self.commit(head)
                    result, _ = self.run_changes()
                    self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                    if code:
                        self.assertIn("لا وصفةَ مقروءةً في HEAD^1", result.stdout)
                        self.assertNotIn("None", result.stdout)
                    self.git("reset", "-q", "--hard", "HEAD^1" if base is None else "HEAD~2")

    def test_recipe_change_and_digest(self) -> None:
        self.commit(b"[llvm]\nversion = \"2\"\n\n[package]\n")
        out = self.outputs()
        self.assertEqual((out["recipe"], out["build"]), ("true", "false"))
        self.assertRegex(out["digest"], SHA256)
        self.assertEqual(out["digest"], ci_decide.build_digest(cwd=self.repo))

    def test_non_latin_file_name_counts(self) -> None:
        # git يهرّب المسارَ غيرَ اللاتينيّ بلا -z، فلا يطابق tools/llvm_build/ ويمرّ الحكمُ بلا بناء.
        self.commit(files={"tools/llvm_build/رقعة.patch": "رقعة\n".encode("utf-8")})
        self.assertIn("tools/llvm_build/رقعة.patch", ci_decide.changed_files(cwd=self.repo))
        self.assertEqual(self.outputs()["recipe"], "true")

    def test_digest_ignores_package_tests_and_decider(self) -> None:
        base = ci_decide.build_digest(cwd=self.repo)
        self.commit(b"[llvm]\nversion = \"1\"\n\n[package]\nlinux-x64 = \"" + b"a" * 64 + b"\"\n",
                    {"tools/llvm_build/test_x.py": b"t\n", "tools/llvm_build/fetch_llvm.py": b"f\n",
                     "tools/llvm_build/ci_decide.py": b"c\n"})
        self.assertEqual(ci_decide.build_digest(cwd=self.repo), base)
        for rel in ("tools/llvm_build/build_llvm.py", ".github/workflows/llvm.yml", "tools/llvm_build/new.txt"):
            with self.subTest(rel=rel):
                before = ci_decide.build_digest(cwd=self.repo)
                self.commit(files={rel: b"changed " + rel.encode() + b"\n"})
                self.assertNotEqual(ci_decide.build_digest(cwd=self.repo), before)

    def test_rename_out_of_recipe_counts(self) -> None:
        # نقلُ سكربتٍ من الوصفة إلى خارجها يظهر باسمه القديم أيضًا.
        (self.repo / "tools" / "llvm_build" / "build_llvm.py").rename(self.repo / "moved.py")
        self.commit()
        self.assertIn("tools/llvm_build/build_llvm.py", ci_decide.changed_files(cwd=self.repo))

    def test_git_failure_fails_with_message(self) -> None:
        # لا أبَ لأوّل إيداعٍ في مستودعٍ جديد: يفشل القرار برسالةٍ في السجلّ، ولا يُفهم فشلُه «لم تتغيّر الوصفة».
        fresh = self.tmp / "fresh"
        fresh.mkdir()
        self.git("init", "-q", "--template=", cwd=fresh)
        with self.assertRaises(ci_decide.Refused):
            ci_decide.changed_files(cwd=fresh)
        result, values = self.run_changes(cwd=fresh)
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::فشل git diff", result.stdout)
        self.assertEqual(values, {})

    def test_refusal_message_in_log(self) -> None:
        result, values = self.run_changes(EVENT="workflow_dispatch", HOSTS="linux-x64", PUBLISH="true",
                                          REF="refs/heads/main")
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::النشرُ من main وحده", result.stdout)

    def test_verdict_command(self) -> None:
        env = {**os.environ, **DecideVerdict.BUILT, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
        ok = subprocess.run([sys.executable, str(HERE / "ci_decide.py"), "verdict"], capture_output=True,
                            text=True, encoding="utf-8", env=env)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn(f"::notice title=llvm-recipe::{ci_decide.NOTICE} d1", ok.stdout)
        bad = subprocess.run([sys.executable, str(HERE / "ci_decide.py"), "verdict"], capture_output=True,
                             text=True, encoding="utf-8", env={**env, "BUILT": "failure"})
        self.assertEqual(bad.returncode, 1)
        self.assertNotIn("::notice", bad.stdout)
        self.assertIn("::error::", bad.stdout)


class MsvcEnvironment(Temp):
    # تحليلُ خرج vcvarsall: set في ملفٍّ بـUTF-16، والإصدارُ برقمَيه الأوّلين، وأسطرُ [ERROR: إن لم يوجد.
    ENTRY = {"msvc_component": "C", "msvc_arch": "x64", "msvc_tools_version": "14.52",
             "windows_sdk_version": "10.0.26100.0"}

    def run_vcvars(self, env_lines: list[str] | None, messages: bytes = b"", returncode: int = 0):
        install = self.tmp / "VS"
        (install / "VC" / "Auxiliary" / "Build").mkdir(parents=True, exist_ok=True)
        (install / "VC" / "Auxiliary" / "Build" / "vcvarsall.bat").write_bytes(b"")
        vswhere = self.tmp / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
        vswhere.parent.mkdir(parents=True, exist_ok=True)
        vswhere.write_bytes(b"")
        self.commands = []

        def fake(command, **kw):
            if isinstance(command, list):
                return subprocess.CompletedProcess(command, 0, stdout=f"{install}\n", stderr="")
            self.commands.append(command)
            target = re.search(r'set > "([^"]+)"', command).group(1)
            if env_lines is not None:
                Path(target).write_bytes("\r\n".join(env_lines).encode("utf-16-le"))
            return subprocess.CompletedProcess(command, returncode, stdout=messages, stderr=b"")

        with mock.patch.dict(os.environ, {"ProgramFiles(x86)": str(self.tmp)}), \
             mock.patch.object(build_llvm.subprocess, "run", side_effect=fake):
            return build_llvm.msvc_environment(self.ENTRY)

    def test_good(self) -> None:
        # رسائلُ بترميز الطرفيّة وبعددٍ فرديٍّ من البايتات لا تمسّ البيئة، فهي في ملفٍّ وحده.
        env, facts = self.run_vcvars(["Path=C:\\ح\\bin", "VCToolsVersion=14.52.35120",
                                      "WindowsSDKVersion=10.0.26100.0\\"], messages=b"odd\x81")
        self.assertEqual(env["Path"], "C:\\ح\\bin")
        self.assertEqual(facts, {"msvc_tools": "14.52.35120", "windows_sdk": "10.0.26100.0"})
        # السطرُ كلُّه: /u فيكتب set بـUTF-16، و&& فلا تُكتب البيئةُ إن فشل vcvarsall، ومعماريةُ المنصّة وإصدارُها.
        target = re.search(r'set > "([^"]+)"', self.commands[0]).group(1)
        vcvarsall = self.tmp / "VS" / "VC" / "Auxiliary" / "Build" / "vcvarsall.bat"
        self.assertEqual(self.commands[0], f'cmd /u /s /c ""{vcvarsall}" x64 -vcvars_ver=14.52 && set > "{target}""')
        self.assertFalse(Path(target).exists(), "بقي الملفّ المؤقّت")

    def test_bom_stripped(self) -> None:
        _, facts = self.run_vcvars(["﻿VCToolsVersion=14.52.1", "WindowsSDKVersion=10.0.26100.0\\"])
        self.assertEqual(facts["msvc_tools"], "14.52.1")

    def test_failure_with_environment_fails(self) -> None:
        # خرج cmd بغير صفر وإن كُتب بعضُ البيئة: لا تُؤخذ بيئةٌ ناقصة.
        self.fails(self.run_vcvars, ["VCToolsVersion=14.52.1", "WindowsSDKVersion=10.0.26100.0\\"],
                   "broke".encode("utf-16-le"), 1, want="broke")

    def test_other_version_fails_with_errors(self) -> None:
        errors = "[ERROR:vcvars.bat] Toolset directory for version '14.52' was not found.\r\n".encode("utf-16-le")
        self.fails(self.run_vcvars, ["VCToolsVersion=14.44.1", "WindowsSDKVersion=10.0.26100.0\\"], errors,
                   want="[ERROR:vcvars.bat]")
        self.assertIn("14.44.1", self.err.getvalue())

    def test_prefix_not_enough(self) -> None:
        # 14.520 ليس 14.52.
        self.fails(self.run_vcvars, ["VCToolsVersion=14.520.1", "WindowsSDKVersion=10.0.26100.0\\"],
                   want="14.520.1")

    def test_sdk_mismatch_fails(self) -> None:
        self.fails(self.run_vcvars, ["VCToolsVersion=14.52.1", "WindowsSDKVersion=10.0.22621.0\\"],
                   want="10.0.22621.0")

    def test_failure_fails_with_messages(self) -> None:
        self.fails(self.run_vcvars, None, "something broke".encode("utf-16-le"), 1, want="something broke")


if __name__ == "__main__":
    unittest.main()
