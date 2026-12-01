"""Tests for build_llvm.py --check-source (Q-7)."""

# فحصُ المصدر لكلّ المنصّات (build_llvm.py --check-source).
# التشغيل: python -m unittest discover -s tools/llvm_build/tests

import contextlib
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import Temp  # noqa: E402
import build_llvm  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
