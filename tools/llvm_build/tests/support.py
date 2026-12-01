"""Shared helpers for the LLVM script tests (Q-7)."""

# ما تشترك فيه ملفّاتُ الاختبار: المجلّدُ المؤقّت، وكتمُ رسائل السكربتين، والخادمُ المحلّيّ، وقارئُ سير العمل
# الصغير، ومستودعُ git للاختبار. واختباراتُ سكربتات LLVM كلُّها بلا بناءٍ ولا إنترنت، فتنتهي في ثوانٍ.

import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

# مجلّدُ السكربتات، لا مجلّدُ الاختبارات: فالاختباراتُ تقرأ الوصفةَ وسيرَي العمل منه.
HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import build_llvm  # noqa: E402
import ci_decide  # noqa: E402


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


PR = {"EVENT": "pull_request", "ACTION": "synchronize", "LABEL": "", "LABELED": "true"}


DISPATCH = {"EVENT": "workflow_dispatch", "HOSTS": "all", "PUBLISH": "false", "REF": "refs/heads/x"}
