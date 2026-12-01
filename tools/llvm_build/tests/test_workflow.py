"""Tests for llvm.yml and gate.yml, the verdict job and the hosts matrix (Q-7)."""

# سيرا العمل llvm.yml وgate.yml، وعملُ الحكم، ومصفوفةُ المنصّات.
# التشغيل: python -m unittest discover -s tools/llvm_build/tests

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import HERE, Temp, WORKFLOW, flow_list, gh_eval, gh_runs, gh_text, mini_yaml  # noqa: E402
import build_llvm  # noqa: E402
import hosts_matrix  # noqa: E402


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
        # والقرار: بناءُ النشر لا يقرأ الذاكرة. فلا تُستعاد فيه، ويُعطى --ccache-cold فيرفض ما وجد.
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


class TestsCommand(unittest.TestCase):
    # البوّابةُ وعملُ preflight يشغّلان الاختباراتِ كلَّها بأمرٍ واحد، فلا يُنسى ملفٌّ جديدٌ في tests/.
    def test_same_discover_command(self) -> None:
        command = "run: python -m unittest discover -s tools/llvm_build/tests\n"
        for name in ("gate.yml", "llvm.yml"):
            with self.subTest(workflow=name):
                text = (WORKFLOW.parent / name).read_bytes().decode("utf-8")
                self.assertEqual(text.count(command), 1, name)
                self.assertNotIn("test_build_llvm", text)


if __name__ == "__main__":
    unittest.main()
