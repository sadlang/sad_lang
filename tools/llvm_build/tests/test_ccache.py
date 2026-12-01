"""Tests for the ccache translation cache (Q-7)."""

# ذاكرةُ الترجمة: ccache ومفتاحُها وبناءُ النشر البارد.
# التشغيل: python -m unittest discover -s tools/llvm_build/tests

import io
import os
import sys
import tarfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import SHA256, Temp  # noqa: E402
import build_llvm  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
