import unittest
from unittest import mock

from claude_tree import segment
from claude_tree.segment import (_clip, _sanitize, active_path, node_ranges, organize, render_outline,
                                 render_turn, split_frozen)
from claude_tree.transcript import Turn

from .helpers import haiku_reply, node


def turns(count, **kw):
    return [Turn(n=i, uuid=f"u{i}", ts="2026-01-10T09:00:00Z", prompt=f"prompt {i}", turn=i, **kw)
            for i in range(1, count + 1)]


class RenderTest(unittest.TestCase):
    def test_clip(self):
        self.assertEqual(_clip("  a \n b  ", 10), "a b")
        self.assertEqual(_clip("abcdef", 6), "abcdef")
        self.assertEqual(_clip("abcdefg", 6), "abcde…")

    def test_render_prompt_turn(self):
        t = Turn(n=3, uuid="u", ts="2026-01-10T09:00:00Z", prompt="do\nit", rewound=True,
                 reply="ok", tools={"Edit": 2, "Bash": 1}, files=[f"f{i}" for i in range(10)],
                 recap="away")
        self.assertEqual(render_turn(t), "\n".join([
            "#3 [2026-01-10] (REWOUND)",
            "USER: do it",
            "CLAUDE: ok",
            "TOOLS: Edit×2, Bash×1",
            "EDITED: " + ", ".join(f"f{i}" for i in range(8)),
            "RECAP: away",
        ]))

    def test_render_step_turn(self):
        t = Turn(n=4, uuid="a", ts="2026-01-10T09:00:00Z", prompt="", kind="step", lead="Next part")
        self.assertEqual(render_turn(t), "#4 [2026-01-10] STEP (same user request as before)\n"
                                         "CLAUDE STARTS: Next part")

    def test_render_long_prompt_is_clipped(self):
        t = Turn(n=1, uuid="u", ts="", prompt="x" * 1000)
        line = render_turn(t).splitlines()[1]
        self.assertEqual(len(line), len("USER: ") + segment.PROMPT_CHARS)

    def test_render_outline(self):
        self.assertEqual(render_outline([]), "(empty)")
        self.assertEqual(render_outline([node(0, 1, "A"), node(1, 2, "B")]),
                         "- [d0 from #1] A\n  - [d1 from #2] B")


class SanitizeTest(unittest.TestCase):
    def test_repairs_model_output(self):
        raw = [
            {"depth": 2, "start_turn": 9, "title": "  first  ", "status": "weird"},
            {"depth": 2, "start_turn": 3, "title": "", "summary": " s ", "status": "active"},
            {"depth": 5, "start_turn": 99, "title": "x" * 50, "status": "rewound"},
            {"start_turn": 12},
        ]
        out = _sanitize(raw, first=10, last=20, prev_depth=-1)
        self.assertEqual([n["depth"] for n in out], [0, 1, 2, 0])   # no jumps, capped at 2
        self.assertEqual([n["start_turn"] for n in out], [10, 10, 20, 20])  # first, monotonic, clamped
        self.assertEqual([n["status"] for n in out], ["done", "active", "rewound", "done"])
        self.assertEqual(out[0]["title"], "first")
        self.assertEqual(out[1]["title"], "(제목 없음)")
        self.assertEqual(out[1]["summary"], "s")
        self.assertEqual(len(out[2]["title"]), 40)

    def test_can_continue_under_previous_node(self):
        out = _sanitize([node(2, 5, "child")], first=5, last=9, prev_depth=1)
        self.assertEqual(out[0]["depth"], 2)


class TreeShapeTest(unittest.TestCase):
    NODES = [node(0, 1, "P1"), node(1, 1, "T1"), node(2, 2, "S1"), node(1, 4, "T2"),
             node(0, 6, "P2"), node(1, 7, "T3")]

    def test_node_ranges(self):
        self.assertEqual(node_ranges(self.NODES, 9),
                         [(1, 5), (1, 3), (2, 3), (4, 5), (6, 9), (7, 9)])

    def test_node_range_never_ends_before_it_starts(self):
        self.assertEqual(node_ranges([node(0, 3, "A"), node(0, 3, "B")], 5), [(3, 3), (3, 5)])

    def test_active_path(self):
        self.assertEqual([n["title"] for n in active_path(self.NODES)], ["P2", "T3"])
        deep_then_up = [node(0, 1, "A"), node(1, 1, "B"), node(2, 1, "C"), node(1, 2, "D")]
        self.assertEqual([n["title"] for n in active_path(deep_then_up)], ["A", "D"])
        self.assertEqual(active_path([]), [])

    def test_split_frozen_keeps_last_phase_provisional(self):
        nodes = [dict(n) for n in self.NODES]
        nodes[1]["status"] = "active"
        frozen, start = split_frozen(nodes, boundary_cap=30)
        self.assertEqual(start, 6)
        self.assertEqual([n["title"] for n in frozen], ["P1", "T1", "S1", "T2"])
        self.assertEqual(frozen[1]["status"], "done")      # frozen nodes are no longer active
        self.assertEqual(nodes[1]["status"], "active")     # input is not mutated

    def test_split_frozen_caps_long_last_phase(self):
        nodes = [node(0, 1, "P"), node(1, 2, "A"), node(1, 40, "B")]
        frozen, start = split_frozen(nodes, boundary_cap=30)
        self.assertEqual((len(frozen), start), (2, 40))

    def test_split_frozen_empty(self):
        self.assertEqual(split_frozen([], 30), ([], 1))


class OrganizeTest(unittest.TestCase):
    def run_organize(self, ts, replies, nodes=None, title=""):
        progress = mock.Mock()
        with mock.patch.object(segment, "call_haiku", side_effect=replies) as call:
            result = organize(ts, nodes or [], title, progress=progress)
        return result, [c.args[0] for c in call.call_args_list], progress

    def test_no_turns_does_not_call_haiku(self):
        with mock.patch.object(segment, "call_haiku") as call:
            self.assertEqual(organize([], [node(0, 1, "A")], "T"), ([node(0, 1, "A")], "T"))
        call.assert_not_called()

    def test_single_window(self):
        ts = turns(3)
        ts[1].rewound = True  # discarded unanswered prompt: not shown to Haiku
        (nodes, title), prompts, _ = self.run_organize(
            ts, [haiku_reply([node(0, 1, "Phase", summary="did it")], title=" New ")])
        self.assertEqual(title, "New")
        self.assertEqual(nodes, [node(0, 1, "Phase", summary="did it")])
        p = prompts[0]
        self.assertIn("SESSION TITLE SO FAR: (none)", p)
        self.assertIn("OUTLINE SO FAR:\n(empty)", p)
        self.assertIn("NODE BUDGET: about 3-5 nodes in total for these 2 turns.", p)
        self.assertIn("TURNS #1–#3:", p)
        self.assertIn("USER: prompt 1", p)
        self.assertNotIn("prompt 2", p)

    def test_windows_continue_from_provisional_phase(self):
        ts = turns(70)
        replies = [haiku_reply([node(0, 1, "P1"), node(0, 31, "P2")], "T1"),
                   haiku_reply([node(0, 31, "P2b"), node(1, 50, "C")], "T2")]
        (nodes, title), prompts, progress = self.run_organize(ts, replies)
        self.assertEqual([(n["title"], n["start_turn"]) for n in nodes],
                         [("P1", 1), ("P2b", 31), ("C", 50)])
        self.assertEqual(title, "T2")
        self.assertIn("TURNS #1–#60:", prompts[0])
        self.assertIn("SESSION TITLE SO FAR: T1", prompts[1])
        self.assertIn("OUTLINE SO FAR:\n- [d0 from #1] P1\n\n", prompts[1])
        self.assertIn("TURNS #31–#70:", prompts[1])
        self.assertEqual([c.args[0] for c in progress.call_args_list], [0.0, 30 / 70])

    def test_window_without_progress_moves_on(self):
        ts = turns(70)
        replies = [haiku_reply([node(0, 1, "All")]), haiku_reply([node(0, 61, "Rest")])]
        (nodes, _), prompts, _ = self.run_organize(ts, replies)
        self.assertIn("TURNS #61–#70:", prompts[1])
        self.assertEqual([(n["title"], n["start_turn"]) for n in nodes], [("All", 1), ("Rest", 61)])

    def test_resumes_existing_tree(self):
        ts = turns(10)
        old = [node(0, 1, "Old", "active"), node(0, 6, "Provisional")]
        (nodes, title), prompts, _ = self.run_organize(
            ts, [haiku_reply([node(1, 6, "Child")], "")], nodes=old, title="Kept")
        self.assertEqual(title, "Kept")  # empty session_title keeps the old one
        self.assertIn("TURNS #6–#10:", prompts[0])
        self.assertEqual([(n["title"], n["depth"], n["status"]) for n in nodes],
                         [("Old", 0, "done"), ("Child", 1, "done")])

    def test_empty_model_output_becomes_placeholder(self):
        (nodes, _), _, _ = self.run_organize(turns(2), [haiku_reply([])])
        self.assertEqual(nodes, [node(0, 1, "(정리 실패)")])


class CallHaikuTest(unittest.TestCase):
    def run_call(self, returncode=0, stdout="", stderr=""):
        done = mock.Mock(returncode=returncode, stdout=stdout, stderr=stderr)
        with mock.patch.object(segment.subprocess, "run", return_value=done) as run, \
                mock.patch.object(segment.Path, "mkdir"):
            return segment.call_haiku("PROMPT"), run

    def test_success(self):
        out, run = self.run_call(stdout='{"structured_output": {"nodes": []}}')
        self.assertEqual(out, {"nodes": []})
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[:4], ["claude", "-p", "--model", "haiku"])
        self.assertIn("--json-schema", cmd)
        self.assertEqual(run.call_args.kwargs["input"], "PROMPT")

    def test_failures(self):
        for kw in ({"returncode": 1, "stderr": "boom"},
                   {"stdout": '{"is_error": true, "result": "bad"}'},
                   {"stdout": '{"structured_output": "not a dict"}'}):
            with self.subTest(kw=kw), self.assertRaises(RuntimeError):
                self.run_call(**kw)


if __name__ == "__main__":
    unittest.main()
