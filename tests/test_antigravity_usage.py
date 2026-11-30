import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "scorebench" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from antigravity_usage import stream_usage  # noqa: E402

CONVERSATION = "c3b66b04-872b-4fbe-a3a4-058a026ef20a"


def init(conversation=CONVERSATION, model="gemini-4-neon-high"):
    return {"event": "init", "conversation_id": conversation,
            "init": {"cwd": "/work", "tools": ["run_command"], "permission_mode": "always-proceed", "model": model}}


def step(index, usage=None, *, state="DONE", conversation=CONVERSATION, **extra):
    update = {"conversation_id": conversation, "step_index": index, "state": state, "step_type": "agent_response"}
    if usage is not None:
        update["usage"] = usage
    update.update(extra)
    return {"event": "step_update", "step_update": update}


def usage(input_tokens, output, cached, thinking=0):
    return {"input_tokens": input_tokens, "output_tokens": output, "thinking_tokens": thinking,
            "cache_read_tokens": cached, "total_tokens": input_tokens + output}


def result(value):
    return {"event": "result", "result": {"conversation_id": CONVERSATION, "status": "SUCCESS", "usage": value}}


class AntigravityUsageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.stream = self.root / "coding-harness.jsonl"
        self.brain = self.root / "brain"
        self.state = self.root / "usage.json"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, *events, tail=""):
        self.stream.write_text("".join(json.dumps(event) + "\n" for event in events) + tail, encoding="utf-8")

    def helper(self, *args, check=True):
        return subprocess.run([sys.executable, str(SCRIPTS / "token_usage.py"), *args, "--state", str(self.state)],
                              text=True, capture_output=True, check=check)

    def test_documented_stream_counts_done_steps_once(self):
        # The headless documentation's own example: two DONE steps whose sum is the result.
        self.write(init(), step(0, step_type="user_input"),
                   step(3, usage(10302, 582, 8113, 551), state="ACTIVE"),
                   step(3, usage(10302, 582, 8113, 551)), step(3, usage(10302, 582, 8113, 551)),
                   step(4, usage(116, 7, 0)), result(usage(10418, 589, 8113, 551)),
                   tail='{"event":"step_upd')  # a partial last line from a killed process
        counted = stream_usage(self.stream, brain_root=self.brain)
        self.assertEqual((counted.input_tokens, counted.output_tokens, counted.cache_read_tokens,
                          counted.thinking_tokens), (10418, 589, 8113, 551))
        self.assertEqual(counted.conversation_id, CONVERSATION)
        self.assertEqual(counted.models, ("gemini-4-neon-high",))

    def test_resumed_conversation_appends_and_result_is_a_floor(self):
        # A resumed process re-announces the same conversation; its result may cover more than its steps.
        self.write(init(), step(1, usage(100, 10, 0)), result(usage(100, 10, 0)),
                   init(), step(3, usage(50, 5, 100)), result(usage(400, 40, 100, 7)))
        counted = stream_usage(self.stream, brain_root=self.brain)
        self.assertEqual((counted.input_tokens, counted.output_tokens, counted.cache_read_tokens,
                          counted.thinking_tokens), (400, 40, 100, 7))

    def test_conflicting_step_and_second_conversation_fail(self):
        self.write(init(), step(1, usage(100, 10, 0)), step(1, usage(101, 10, 0)))
        with self.assertRaisesRegex(ValueError, "conflicting"):
            stream_usage(self.stream, brain_root=self.brain)
        self.write(init(), init("another"))
        with self.assertRaisesRegex(ValueError, "multiple Antigravity conversations"):
            stream_usage(self.stream, brain_root=self.brain)
        self.write(init(), step(1, usage(100, 10, 0, 11)))
        with self.assertRaisesRegex(ValueError, "thinking_tokens exceed"):
            stream_usage(self.stream, brain_root=self.brain)
        self.write(init(), step(1, {"input_tokens": -1, "output_tokens": 1, "cache_read_tokens": 0}))
        with self.assertRaisesRegex(ValueError, "invalid Antigravity input_tokens"):
            stream_usage(self.stream, brain_root=self.brain)

    def test_subagents_count_from_stream_or_their_transcript(self):
        spawn = step(5, None, step_type="tool", subagent_info={"subagents": [
            {"type_name": "general", "conversation_id": "child-streamed"},
            {"type_name": "general", "conversation_id": "child-quiet"}]})
        self.write(init(), step(1, usage(100, 10, 0)), spawn,
                   step(0, usage(20, 2, 0), conversation="child-streamed"))
        with self.assertRaisesRegex(ValueError, "child-quiet has no transcript"):
            stream_usage(self.stream, brain_root=self.brain)
        transcript = self.brain / "child-quiet" / ".system_generated" / "logs" / "transcript.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"step_index": 0, "type": "USER_INPUT", "status": "DONE"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "model": "gemini-4-hydrogen-medium",
             "input_tokens": 300, "cache_read_tokens": 40, "output_tokens": 30},
        ]) + "\n", encoding="utf-8")
        counted = stream_usage(self.stream, brain_root=self.brain)
        self.assertEqual((counted.input_tokens, counted.output_tokens, counted.cache_read_tokens),
                         (420, 42, 40))
        # A result that already includes the subagents is not added twice.
        with self.stream.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(result(usage(420, 42, 40))) + "\n")
        counted = stream_usage(self.stream, brain_root=self.brain)
        self.assertEqual((counted.input_tokens, counted.output_tokens), (420, 42))

    def test_helper_reports_exact_disjoint_counters(self):
        self.write(init())
        started = json.loads(self.helper("start", "--antigravity-jsonl", str(self.stream), "--allow-empty").stdout)
        self.assertEqual(started["baseline_total_tokens"], 0)
        self.write(init(), step(3, usage(10302, 582, 8113, 551)), step(4, usage(116, 7, 0)))
        flags = self.helper("flags", "--antigravity-jsonl", str(self.stream)).stdout
        for expected in ("--total-tokens 11007", "--input-tokens 10418", "--output-tokens 589",
                         "--cache-creation-tokens 0", "--cache-read-tokens 8113",
                         "--reasoning-output-tokens 551", "--usage-source antigravity_cli",
                         "--tokens-total-source antigravity_stream_jsonl"):
            self.assertIn(expected, flags)
        other = self.root / "other.jsonl"
        other.write_text(json.dumps(init()) + "\n", encoding="utf-8")
        refused = self.helper("flags", "--antigravity-jsonl", str(other), check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("source file changed", refused.stderr)


if __name__ == "__main__":
    unittest.main()
