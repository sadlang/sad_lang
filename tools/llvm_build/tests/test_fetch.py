"""Tests for downloading, host detection and fetch_llvm.py (Q-7)."""

# التنزيلُ والاستئنافُ من خادمٍ محلّيّ، وتعرُّفُ منصّة الجهاز، وسكربتُ التنزيل fetch_llvm.py.
# التشغيل: python -m unittest discover -s tools/llvm_build/tests

import hashlib
import os
import subprocess
import sys
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import Handler, Server, Temp, quiet  # noqa: E402
import build_llvm  # noqa: E402
import fetch_llvm  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
