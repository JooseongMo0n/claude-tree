import contextlib
import io
import re
import unittest
from unittest import mock

from claude_tree import cli, store

from .helpers import SandboxTestCase, haiku_reply, node, strip_ansi

TREE = [node(0, 1, "Setup", summary="Set up the repo."),
        node(1, 1, "README", summary="Wrote the README."),
        node(1, 2, "Typo", "active", summary="Fixed a typo.")]


def run_main(argv, stdin=None):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), mock.patch("builtins.input", side_effect=stdin or EOFError):
        cli.main(argv)
    return strip_ansi(out.getvalue())


class TimeFormatTest(SandboxTestCase):
    A, B, C = "2026-01-10T09:00:00.000Z", "2026-01-10T16:05:30Z", "2026-01-12T08:00:00Z"

    def test_span(self):
        self.assertEqual(cli._span(self.A, self.B), "01/10 09:00–16:05")
        self.assertEqual(cli._span(self.A, self.C), "01/10 09:00–01/12 08:00")
        self.assertEqual(cli._span(self.A, "2026-01-10T09:00:59Z"), "01/10 09:00")
        self.assertEqual(cli._span(self.A, ""), "01/10 09:00")
        self.assertEqual(cli._span("", self.A), "")
        self.assertEqual(cli._span("garbage", self.A), "")

    def test_start(self):
        self.assertEqual(cli._start(self.B, self.A), "16:05")
        self.assertEqual(cli._start(self.C, self.A), "01/12 08:00")
        self.assertEqual(cli._start(self.C, ""), "01/12 08:00")
        self.assertEqual(cli._start("", self.A), "")

    def test_dates(self):
        self.assertEqual(cli._dates(self.A, self.B), "01/10")
        self.assertEqual(cli._dates(self.A, self.C), "01/10–01/12")
        self.assertEqual(cli._dates("", self.C), "")

    def test_local_time_zone_is_applied(self):
        self._set_tz("Asia/Seoul")
        self.assertEqual(cli._span(self.A, self.B), "01/10 18:00–01/11 01:05")


class RenderTreeTest(SandboxTestCase):
    def setUp(self):
        super().setUp()
        self.path = self.install("basic.jsonl")
        self.call_haiku.side_effect = [haiku_reply(TREE, "Demo")]
        store.update(self.path)

    def lines(self, **kw):
        out = [strip_ansi(l) for l in cli.render_tree("basic", **kw)]
        out[1] = re.sub(r"\d\d:\d\d 기준$", "HH:MM 기준", out[1])
        return out

    def test_tree(self):
        self.assertEqual(self.lines(), [
            "",
            "Demo  01/10 · 프롬프트 2개 · HH:MM 기준",
            "└─ ✔ Setup  01/10 09:00–10:00",
            "   ├─ ✔ README  09:00",
            "   └─ ● Typo  10:00  ← 지금",
        ])

    def test_verbose_and_note(self):
        self.assertEqual(self.lines(verbose=True, note="이전 정리예요")[2:], [
            "이전 정리예요",
            "└─ ✔ Setup  01/10 09:00–10:00",
            "   │  Set up the repo.",
            "   ├─ ✔ README  09:00",
            "   │     Wrote the README.",
            "   └─ ● Typo  10:00  ← 지금",
            "         Fixed a typo.",
        ])

    def test_siblings_and_statuses(self):
        cache = store.load_cache("basic")
        cache["nodes"] = [node(0, 1, "Tried", "abandoned"), node(1, 1, "Sub", "rewound"),
                          node(0, 2, "Kept")]
        store.save_cache("basic", cache)
        self.assertEqual(self.lines()[2:], [
            "├─ ✗ Tried  01/10 09:00",
            "│  └─ ↩ Sub  09:00",
            "└─ ✔ Kept  01/10 10:00  ← 지금",
        ])

    def test_dim_titles_for_discarded_work(self):
        cache = store.load_cache("basic")
        cache["nodes"] = [node(0, 1, "Tried", "abandoned")]
        store.save_cache("basic", cache)
        raw = cli.render_tree("basic")[2]
        self.assertIn(f"{cli.DIM}Tried{cli.RESET}", raw)

    def test_no_cache(self):
        self.assertEqual(cli.render_tree("missing"), [])


class MainTest(SandboxTestCase):
    def setUp(self):
        super().setUp()
        self.path = self.install("basic.jsonl")
        getcwd = mock.patch.object(cli.os, "getcwd", return_value="/work/demo")
        getcwd.start()
        self.addCleanup(getcwd.stop)

    def test_show_first_run_then_cached(self):
        self.call_haiku.side_effect = [haiku_reply(TREE, "Demo")]
        out = run_main([])
        self.assertIn("└─ ● Typo  10:00  ← 지금", out)
        self.assertNotIn("Set up the repo.", out)
        out = run_main(["-v"])
        self.assertIn("Set up the repo.", out)
        self.assertEqual(self.call_haiku.call_count, 1)

    def test_show_new_prompts_shows_previous_tree_first(self):
        self.call_haiku.side_effect = [haiku_reply(TREE, "Demo"), haiku_reply([node(0, 1, "Merged")], "Demo")]
        run_main([])
        with open(self.path, "a", encoding="utf-8") as f:
            f.write('{"type":"user","uuid":"u3","parentUuid":"a5","timestamp":"2026-01-10T11:00:00Z",'
                    '"message":{"role":"user","content":"one more"}}\n')
        out = run_main([])
        self.assertIn("이전 정리예요 · 새 프롬프트 1개 반영 전", out)
        self.assertIn("└─ ✔ Merged  01/10 09:00–11:00  ← 지금", out)

    def test_show_reports_haiku_failure(self):
        self.call_haiku.side_effect = RuntimeError("claude -p 실패: not logged in\nmore")
        out = run_main([])
        self.assertIn("정리하지 못했어요: claude -p 실패: not logged in", out)
        self.assertNotIn("more", out)

    def test_session_option_and_positional_id(self):
        self.call_haiku.side_effect = [haiku_reply(TREE, "Demo")]
        self.assertIn("Typo", run_main(["--session", "basic"]))
        self.assertTrue(store.cache_path("basic").exists())
        self.assertEqual(run_main(["off", "basic"]).strip(), "tree 캐시를 지웠어요: basic")
        self.assertFalse(store.cache_path("basic").exists())
        self.assertIn("tree 캐시를 지웠어요", run_main(["off"]))  # no cache: still fine

    def test_unknown_session(self):
        with self.assertRaises(SystemExit) as cm:
            run_main(["--session", "nope"])
        self.assertEqual(cm.exception.code, "세션을 찾을 수 없어요: nope")

    def test_no_sessions_in_directory(self):
        with mock.patch.object(cli.os, "getcwd", return_value="/empty/dir"), \
                self.assertRaises(SystemExit) as cm:
            run_main([])
        self.assertIn("/empty/dir", cm.exception.code)

    def test_bad_command_is_argparse_error(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            run_main(["delete"])
        self.assertEqual(cm.exception.code, 2)

    def test_pick(self):
        self.install("rewind.jsonl")
        sessions = cli.list_sessions("/work/demo")
        with mock.patch.object(cli, "show") as show:
            out = run_main(["--pick"], stdin=["2"])
        show.assert_called_once_with(sessions[1], False)
        self.assertRegex(out, r" 1\.    \d\d/\d\d \d\d:\d\d  (Demo session|rewind)\n")

    def test_pick_cancel(self):
        for answer in (["abc"], ["99"], EOFError, KeyboardInterrupt):
            with self.subTest(answer=answer), mock.patch.object(cli, "show") as show, \
                    self.assertRaises(SystemExit) as cm:
                run_main(["--pick"], stdin=answer)
            self.assertEqual(cm.exception.code, "취소했어요.")
            show.assert_not_called()

    def test_pick_zero_or_negative_is_rejected(self):
        # `shown[k - 1]` must not pick from the end of the list for 0 or negative numbers.
        for answer in (["0"], ["-1"]):
            with self.subTest(answer=answer), mock.patch.object(cli, "show") as show, \
                    self.assertRaises(SystemExit) as cm:
                run_main(["--pick"], stdin=answer)
            self.assertEqual(cm.exception.code, "취소했어요.")
            show.assert_not_called()

    def test_peek_title(self):
        self.assertEqual(cli._peek_title(self.path), "Demo session")
        rw = self.install("rewind.jsonl", sid="0123456789abcdef")
        self.assertEqual(cli._peek_title(rw), "01234567")


if __name__ == "__main__":
    unittest.main()
