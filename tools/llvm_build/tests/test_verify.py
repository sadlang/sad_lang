"""Tests for verifying the install, glibc, sanitizers, bootstrap copy and stamp (Q-7)."""

# التحقّقُ: الناتجُ بإزاء الوصفة، وglibc، ومكتباتُ الكاشفات، والحزمةُ الرسميّة وما يُنسخ منها، والختم.
# التشغيل: python -m unittest discover -s tools/llvm_build/tests

import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import Temp, can_symlink  # noqa: E402
import build_llvm  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
