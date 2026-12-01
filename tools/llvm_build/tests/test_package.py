"""Tests for packaging and extracting round trip (Q-7)."""

# الحزمُ والفكُّ ذهابًا وإيابًا.
# التشغيل: python -m unittest discover -s tools/llvm_build/tests

import faulthandler
import io
import os
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import Temp, can_symlink  # noqa: E402
import build_llvm  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
