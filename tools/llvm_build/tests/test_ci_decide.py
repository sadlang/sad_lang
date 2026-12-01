"""Tests for ci_decide.py decisions (Q-7)."""

# قراراتُ ci_decide.py: هل تغيّرت الوصفة، وهل يُبنى، وهل ينجح الحكم.
# التشغيل: python -m unittest discover -s tools/llvm_build/tests

import contextlib
import io
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import DISPATCH, GitRepo, HERE, PR, SHA256, Temp  # noqa: E402
import build_llvm  # noqa: E402
import ci_decide  # noqa: E402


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
        for path in ("tools/llvm_build/tests/test_recipe.py", "tools/llvm_build/tests/support.py",
                     "tools/llvm_build/fetch_llvm.py",
                     "tools/llvm_build/ci_decide.py", ".github/workflows/gate.yml", "README.md",
                     "tools/llvm_build_x/a", ".github/workflows/llvm.yml.bak", "x/tools/llvm_build/a"):
            self.assertFalse(ci_decide.relevant(path), path)
        # والاختباراتُ ما في tests/ وحده: لا اختبارٌ في المجلّد نفسِه، ولا مجلّدٌ آخرُ يشبه اسمَه.
        for path in ("tools/llvm_build/test_x.py", "tools/llvm_build/sub/test_x.py",
                     "tools/llvm_build/tests_x/a.py", "tools/llvm_build/tests"):
            self.assertTrue(ci_decide.relevant(path), path)

    def test_pull_request(self) -> None:
        cases = [
            # (الملفّات، الوصفةُ نفسها بلا [package]، الحدث، المتوقَّع recipe/build/reuse)
            (["README.md"], False, PR, ("false", "false", "false")),
            (["tools/llvm_build/tests/test_recipe.py", "tools/llvm_build/fetch_llvm.py",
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
        for path in ("README.md", "tools/llvm_build/tests/test_recipe.py", "tools/llvm_build/tests/support.py",
                     "tools/llvm_build/fetch_llvm.py", "src/x.rs"):
            self.assertFalse(ci_decide.unsafe_between(path), path)
        # واختبارٌ خارجَ tests/ يقدر أن يستورده الحكم، فهو كسائر السكربتات.
        self.assertTrue(ci_decide.unsafe_between("tools/llvm_build/test_x.py"))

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
                    {"tools/llvm_build/tests/test_x.py": b"t\n", "tools/llvm_build/tests/support.py": b"s\n",
                     "tools/llvm_build/fetch_llvm.py": b"f\n", "tools/llvm_build/ci_decide.py": b"c\n"})
        self.assertEqual(ci_decide.build_digest(cwd=self.repo), base)
        for rel in ("tools/llvm_build/build_llvm.py", ".github/workflows/llvm.yml", "tools/llvm_build/new.txt",
                    "tools/llvm_build/test_x.py"):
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


if __name__ == "__main__":
    unittest.main()
