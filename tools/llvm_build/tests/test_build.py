"""Tests for build_llvm.py commands, deadline and MSVC environment (Q-7)."""

# build_llvm.py بأوامره، والمهلةُ الداخليّة، وأدواتُ مايكروسوفت.
# التشغيل: python -m unittest discover -s tools/llvm_build/tests

import contextlib
import io
import os
import re
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import REAL_LOG, Temp, quiet  # noqa: E402
import build_llvm  # noqa: E402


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
        # والقرار: أوامرُ البناء بـccache هي نفسُها بغيره، ويزيد أمرُ cmake المشغِّلَ وحده (ثلاثة تعريفاتٍ في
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
