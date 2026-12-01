"""Tests for the LLVM recipe: filters, cmake definitions, consistency and digest (Q-7)."""

# الوصفة: المرشِّحان، وتعريفاتُ cmake لكلّ منصّة، واتّساقُ الوصفة، وبصمتُها بلا [package].
# التشغيل: python -m unittest discover -s tools/llvm_build/tests

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import GitRepo, HERE, SHA256, quiet  # noqa: E402
import build_llvm  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
