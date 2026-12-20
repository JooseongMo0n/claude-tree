import os
import tempfile
import unicodedata
import unittest
from pathlib import Path

from claude_tree import transcript
from claude_tree.transcript import Turn, _is_real_prompt, _short_path, _text_of, load_session

from .helpers import SandboxTestCase, chain, fixture, text, tool, user, write_jsonl


class TextOfTest(unittest.TestCase):
    def test_string_content(self):
        self.assertEqual(_text_of("hi"), "hi")

    def test_text_and_image_blocks(self):
        content = [{"type": "text", "text": "a"}, {"type": "image"}, "junk", {"type": "text", "text": "b"}]
        self.assertEqual(_text_of(content), "a\n[이미지]\nb")

    def test_tool_result_is_not_user_text(self):
        self.assertIsNone(_text_of([{"type": "text", "text": "a"}, {"type": "tool_result"}]))

    def test_unusable_content(self):
        for content in (None, 3, {"type": "text"}, [], [{"type": "tool_use"}]):
            with self.subTest(content=content):
                self.assertIsNone(_text_of(content))


class IsRealPromptTest(unittest.TestCase):
    def check(self, content, **extra):
        return _is_real_prompt(user("u", None, content, "2026-01-01T00:00:00Z", **extra))

    def test_plain_prompt_is_cleaned(self):
        raw = "fix it<system-reminder>x\ny</system-reminder>\n\n\n\n<pasted_content id=1>log</pasted_content>"
        self.assertEqual(self.check(raw), "fix it\n\nlog")

    def test_noise_is_dropped(self):
        for raw in ("<local-command-stdout>x</local-command-stdout>", "<command-name>/clear</command-name>",
                    "<task-notification>done</task-notification>", "[Request interrupted by user]",
                    "<bash-input>ls</bash-input>", "/compact", "/review-pr 12", "  ",
                    "<system-reminder>only a reminder</system-reminder>"):
            with self.subTest(raw=raw):
                self.assertIsNone(self.check(raw))

    def test_long_text_starting_with_slash_is_kept(self):
        self.assertEqual(self.check("/compact " + "x" * 90), "/compact " + "x" * 90)

    @unittest.expectedFailure
    def test_two_line_prompt_starting_with_slash_word_is_kept(self):
        # Known bug: SLASH_RE is meant for one-line commands, but its `\s` also matches a newline,
        # so a short two-line prompt such as "/review\nwhy does this fail?" is dropped.
        self.assertEqual(self.check("/review\nwhy does this fail?"), "/review\nwhy does this fail?")

    def test_meta_sidechain_and_compact_summary_are_dropped(self):
        for flag in ("isMeta", "isSidechain", "isCompactSummary"):
            with self.subTest(flag=flag):
                self.assertIsNone(self.check("hello", **{flag: True}))

    def test_non_user_record(self):
        self.assertIsNone(_is_real_prompt({"type": "assistant", "message": {"content": "x"}}))


class ShortPathTest(unittest.TestCase):
    def test_relative_to_cwd(self):
        self.assertEqual(_short_path("/work/demo/src/a.py", "/work/demo/"), "src/a.py")

    def test_home_is_abbreviated(self):
        p = str(Path.home() / "other" / "b.py")
        self.assertEqual(_short_path(p, "/work/demo"), "~/other/b.py")

    def test_sibling_prefix_is_not_cwd(self):
        self.assertEqual(_short_path("/work/demo2/a.py", "/work/demo"), "/work/demo2/a.py")


class LoadSessionFixturesTest(unittest.TestCase):
    def test_basic(self):
        s = load_session(fixture("basic.jsonl"))
        self.assertEqual((s.session_id, s.ai_title, s.cwd), ("basic", "Demo session", "/work/demo"))
        self.assertEqual([t.prompt for t in s.turns], ["Add a README", "Now fix the typo\n[이미지]"])
        t1, t2 = s.turns
        self.assertEqual((t1.n, t1.turn, t1.kind, t1.rewound), (1, 1, "prompt", False))
        self.assertEqual(t1.reply, "Done: README added.")
        self.assertEqual(t1.tools, {"Write": 1, "Read": 1})
        self.assertEqual(t1.files, ["README.md"])  # Read is not an edit
        self.assertEqual(t2.tools, {"Edit": 3})
        self.assertEqual(t2.files, ["/elsewhere/notes.txt", "README.md"])  # deduplicated, in order
        self.assertEqual(t2.recap, "Fixed a typo in the notes.")
        self.assertEqual(t2.reply, "Typo fixed.")

    def test_rewind(self):
        turns = load_session(fixture("rewind.jsonl")).turns
        self.assertEqual([t.uuid for t in turns], ["uA", "uB", "uC", "uD"])
        self.assertEqual([t.rewound for t in turns], [True, False, True, False])
        # uA was answered before being discarded; uC was just edited and re-sent
        self.assertEqual([t.discarded_unanswered for t in turns], [False, False, True, False])
        self.assertEqual(turns[0].tools, {"Read": 1})

    def test_compaction_is_followed_through_logical_parent(self):
        turns = load_session(fixture("compaction.jsonl")).turns
        self.assertEqual([t.prompt for t in turns], ["Before compaction", "After compaction"])
        self.assertEqual([t.rewound for t in turns], [False, False])
        self.assertEqual([t.reply for t in turns], ["Reply one.", "Reply two."])

    def test_empty_file(self):
        s = load_session(fixture("empty.jsonl"))
        self.assertEqual((s.turns, s.ai_title, s.cwd), ([], "", ""))

    def test_malformed_lines_and_missing_fields_are_tolerated(self):
        s = load_session(fixture("malformed.jsonl"))
        self.assertEqual(len(s.turns), 1)
        t = s.turns[0]
        self.assertEqual(t.prompt, "Only prompt with odd records around it")
        self.assertFalse(t.rewound)
        self.assertEqual(t.tools, {"?": 1})  # tool_use without a name
        self.assertEqual(t.reply, "")

    @unittest.expectedFailure
    def test_valid_json_that_is_not_an_object(self):
        # Known bug: json.loads() succeeds on `[1, 2]` or `null`, then rec.get() raises AttributeError.
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.jsonl"
            p.write_text('[1, 2]\nnull\n' + fixture("compaction.jsonl").read_text(), encoding="utf-8")
            self.assertEqual(len(load_session(p).turns), 2)


class StepSplitTest(unittest.TestCase):
    TS = "2026-05-01T09:00:00.000Z"

    def session(self, blocks, **user_extra):
        with tempfile.TemporaryDirectory() as d:
            recs = [user("u1", None, "Refactor everything", self.TS, **user_extra)]
            recs += chain(blocks, "u1", "a", self.TS)
            return load_session(write_jsonl(Path(d) / "s.jsonl", recs)).turns

    def long_turn(self):
        return [
            text("Starting the refactor now"),
            tool("Edit", file_path="/work/demo/a.py"), tool("Bash"), tool("Read"),
            text("Moving on to the tests part"),
            tool("Edit", file_path="/work/demo/test_a.py"), tool("Bash"), tool("Bash"),
            text("short"),
            tool("Bash"), tool("Bash"),
            text("All finished with everything."),
        ]

    def test_long_turn_is_split_at_progress_messages(self):
        head, step = self.session(self.long_turn())
        self.assertEqual((head.n, head.kind, head.turn), (1, "prompt", 1))
        self.assertEqual(head.reply, "Starting the refactor now")
        self.assertEqual(head.tools, {"Edit": 1, "Bash": 1, "Read": 1})
        self.assertEqual(head.files, ["a.py"])
        self.assertEqual((step.n, step.kind, step.turn, step.prompt), (2, "step", 1, ""))
        self.assertEqual(step.uuid, "a4")
        self.assertEqual(step.lead, "Moving on to the tests part")
        self.assertEqual(step.tools, {"Edit": 1, "Bash": 4})
        self.assertEqual(step.files, ["test_a.py"])
        self.assertEqual(step.reply, "All finished with everything.")  # last text wins

    def test_below_tool_threshold_is_not_split(self):
        blocks = [b for b in self.long_turn() if b.get("name") != "Bash"]
        self.assertEqual(len(self.session(blocks)), 1)

    def test_rewound_turn_is_not_split(self):
        recs_blocks = self.long_turn()
        with tempfile.TemporaryDirectory() as d:
            recs = [user("u1", None, "Refactor everything", self.TS)]
            recs += chain(recs_blocks, "u1", "a", self.TS)
            recs.append(user("u2", None, "start over", "2026-05-01T10:00:00.000Z"))
            turns = load_session(write_jsonl(Path(d) / "s.jsonl", recs)).turns
        self.assertEqual([(t.kind, t.rewound) for t in turns], [("prompt", True), ("prompt", False)])

    def test_turn_dataclass_helpers(self):
        t = Turn(n=1, uuid="x", ts="", prompt="p", rewound=True)
        self.assertTrue(t.discarded_unanswered)
        t.tools["Read"] = 1
        self.assertFalse(t.discarded_unanswered)
        self.assertEqual(t.to_dict()["tools"], {"Read": 1})


class SessionDiscoveryTest(SandboxTestCase):
    def test_project_dir_name(self):
        self.assertEqual(transcript.project_dir_for("/Users/me/my.app_x"),
                         self.projects / "-Users-me-my-app-x")

    def test_korean_path_found_in_either_normalization(self):
        # NFC "이력서" is 3 characters, NFD is 8 jamo: the folder names differ only in dash count
        def folder(form):
            return self.projects / ("-Users-me-" + "-" * len(unicodedata.normalize(form, "이력서")))
        cwd = "/Users/me/이력서"
        nfc, nfd = folder("NFC"), folder("NFD")
        self.assertNotEqual(nfc, nfd)
        nfd.mkdir()  # fallback when only the NFD-named folder exists
        self.assertEqual(transcript.project_dir_for(unicodedata.normalize("NFC", cwd)), nfd)
        nfc.mkdir()  # NFC wins when both exist, whatever form the cwd came in
        self.assertEqual(transcript.project_dir_for(unicodedata.normalize("NFD", cwd)), nfc)

    def test_list_sessions_newest_first(self):
        old = self.install("basic.jsonl", sid="old")
        new = self.install("rewind.jsonl", sid="new")
        os.utime(old, (1_000_000, 1_000_000))
        os.utime(new, (2_000_000, 2_000_000))
        self.assertEqual(transcript.list_sessions("/work/demo"), [new, old])
        self.assertEqual(transcript.list_sessions("/nowhere"), [])

    def test_find_session(self):
        p = self.install("basic.jsonl", sid="abc-123")
        self.assertEqual(transcript.find_session("abc-123"), p)
        self.assertIsNone(transcript.find_session("missing"))


if __name__ == "__main__":
    unittest.main()
