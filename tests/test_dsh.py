import contextlib
import io
import json
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "other-history"))

from scripts.adapters import dsh
from scripts import read_history
from scripts.core.models import SessionCandidate, SessionMeta
from scripts.core.slicer import slice_turns


class DshAdapterTests(unittest.TestCase):
    def fixture_rows(self):
        return [
            {"type": "session", "id": "synthetic-1", "cwd": "/tmp/demo", "delegationDepth": 0},
            {"type": "session/title", "data": {"title": "Synthetic session"}},
            {"type": "user/message", "time": 1700000000000,
             "data": {"content": [{"type": "text", "text": "hello"}]}},
            {"type": "tool/call", "time": 1700000001000,
             "data": {"callId": "c1", "name": "read_file", "arguments": "x", "turn": 1}},
            {"type": "tool/result", "time": 1700000002000,
             "data": {"message": {"source": {"callId": "c1"}, "content": [
                 {"type": "text", "text": "ok"},
                 {"type": "image", "attachment": {"name": "plot.png", "mediaType": "image/png"}},
             ]}, "turn": 1}},
            {"type": "assistant/message", "time": 1700000003000,
             "data": {"turn": 1, "message": {"content": [{"type": "text", "text": "done"}],
                                                        "source": {"model": "test-model"}},
                      "usage": {"inputTokens": 2, "outputTokens": 3, "totalTokens": 5}}},
            {"type": "turn/end", "time": 1700000004000,
             "data": {"reason": {"kind": "completed"}}},
        ]

    def write_fixture(self, directory, rows):
        path = Path(directory) / "session.v4.jsonl.zstd"
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return path

    def test_dialogue_tools_attachments_and_stats(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_fixture(directory, self.fixture_rows())

            @contextlib.contextmanager
            def plain_reader(_):
                with path.open("rb") as handle:
                    yield handle

            with patch.object(dsh, "_decompressed", plain_reader):
                adapter = dsh.DshAdapter()
                stat = path.stat()
                candidate = SessionCandidate(
                    "dsh", str(path), "synthetic-1", str(path), adapter=adapter,
                    mtime=stat.st_mtime, size_bytes=stat.st_size,
                )
                meta = adapter.peek_meta(candidate)
                result = adapter.read_session(candidate, with_tools=True)
                stats = adapter.read_stats(candidate)

            self.assertEqual(meta.title, "Synthetic session")
            self.assertEqual(len(result.turns), 2)
            self.assertEqual(result.turns[1].preceding_tools[0].name, "read_file")
            self.assertIn("[attachments:", result.turns[1].preceding_tools[0].sample_output)
            self.assertEqual(stats.model, "test-model")
            self.assertEqual(stats.total_usage.total_tokens, 5)
            self.assertEqual(stats.status, "completed")

    def test_paths_prefer_v4_per_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session = root / "project" / "session-synthetic"
            session.mkdir(parents=True)
            (session / "session.v3.jsonl.zstd").write_bytes(b"")
            (session / "session.v4.jsonl.zstd").write_bytes(b"")
            paths = dsh.DshAdapter._paths(root)
            self.assertEqual([path.name for path in paths], ["session.v4.jsonl.zstd"])

    def test_tool_result_pairs_across_dialogue_and_read_indexes_are_sequential(self):
        rows = [
            {"type": "session", "id": "synthetic-2", "cwd": "/tmp/demo", "delegationDepth": 0},
            {"type": "turn/start", "data": {"turn": 7}},
            {"type": "user/message", "data": {"content": [{"type": "text", "text": "hello"}]}},
            {"type": "tool/call", "data": {"callId": "c7", "name": "search", "arguments": "q"}},
            {"type": "user/message", "data": {"content": [{"type": "text", "text": "follow up"}]}},
            {"type": "tool/result", "data": {"toolCallId": "c7", "message": {
                "content": [{"type": "text", "text": "result"}], "isError": False,
            }}},
            {"type": "assistant/message", "data": {"turn": 7, "message": {
                "content": [{"type": "text", "text": "done"}], "source": {"model": "m"},
            }}},
            {"type": "tool/call", "data": {"callId": "c8", "name": "finalize", "arguments": "{}"}},
            {"type": "turn/end", "data": {"reason": {"kind": "completed"}}},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_fixture(directory, rows)

            @contextlib.contextmanager
            def plain_reader(_):
                with path.open("rb") as handle:
                    yield handle

            with patch.object(dsh, "_decompressed", plain_reader):
                adapter = dsh.DshAdapter()
                stat = path.stat()
                candidate = SessionCandidate("dsh", str(path), "synthetic-2", str(path), adapter=adapter,
                                             mtime=stat.st_mtime, size_bytes=stat.st_size)
                result = adapter.read_session(candidate, with_tools=True)

            self.assertEqual([turn.index for turn in result.turns], [1, 2, 3])
            tools = [tool for turn in result.turns for tool in turn.preceding_tools]
            self.assertEqual(len(tools), 1)
            self.assertEqual(tools[0].name, "search")
            self.assertEqual(tools[0].sample_output, "result")
            self.assertEqual(result.total_turns, 3)
            self.assertEqual(result.meta.turn_count, 3)
            self.assertEqual(result.trailing_tools[0].name, "finalize")
            sliced = slice_turns(result, index=3)
            self.assertEqual([turn.index for turn in sliced.turns], [3])
            self.assertEqual([tool.name for tool in sliced.trailing_tools], ["finalize"])

    def test_global_query_skips_dsh_when_decoder_is_missing(self):
        class MissingDecoder:
            def contains_query(self, candidate, query):
                raise dsh.DshCompressionUnavailable()

        class MatchingAdapter:
            def contains_query(self, candidate, query):
                return True

        candidates = []
        for agent, adapter in (("dsh", MissingDecoder()), ("codex", MatchingAdapter())):
            meta = SessionMeta(agent, agent, agent, "/tmp/" + agent, project_name=agent)
            candidates.append(SessionCandidate(agent, meta.locator, agent, meta.locator,
                                               adapter=adapter, meta=meta))
        args = Namespace(agent=None, exclude_agent=[], include_subagents=False, cwd=None,
                         cmd="list", all=True, query="needle", limit=20, json=True)
        output, error = io.StringIO(), io.StringIO()
        with patch.object(read_history, "discover_all_sessions", return_value=candidates), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            code = read_history._list(args)
        self.assertEqual(code, 0)
        self.assertIn('"agent": "codex"', output.getvalue())
        self.assertNotIn('"agent": "dsh"', output.getvalue())
        self.assertIn("dsh body search needs a Zstandard decoder", error.getvalue())

    def test_dsh_only_query_reports_missing_decoder(self):
        class MissingDecoder:
            def contains_query(self, candidate, query):
                raise dsh.DshCompressionUnavailable()

        meta = SessionMeta("dsh", "dsh", "dsh", "/tmp/dsh", project_name="dsh")
        candidate = SessionCandidate("dsh", "/tmp/dsh", "dsh", "/tmp/dsh",
                                     adapter=MissingDecoder(), meta=meta)
        args = Namespace(agent=["dsh"], exclude_agent=[], include_subagents=False, cwd=None,
                         cmd="list", all=True, query="needle", limit=20, json=True)
        output, error = io.StringIO(), io.StringIO()
        with patch.object(read_history, "discover_all_sessions", return_value=[candidate]), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            code = read_history._list(args)
        self.assertEqual(code, 2)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("error: dsh body search needs a Zstandard decoder", error.getvalue())

    def test_running_status_survives_a_later_turn_start(self):
        rows = self.fixture_rows() + [
            {"type": "turn/start", "data": {"turn": 2}},
            {"type": "user/message", "data": {"content": [{"type": "text", "text": "still working"}]}},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_fixture(directory, rows)

            @contextlib.contextmanager
            def plain_reader(_):
                with path.open("rb") as handle:
                    yield handle

            with patch.object(dsh, "_decompressed", plain_reader):
                adapter = dsh.DshAdapter()
                stat = path.stat()
                candidate = SessionCandidate("dsh", str(path), "synthetic-3", str(path), adapter=adapter,
                                             mtime=stat.st_mtime, size_bytes=stat.st_size)
                stats = adapter.read_stats(candidate)

            self.assertEqual(stats.status, "running")

    def test_missing_decoder_is_reported_for_queries_and_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "sessions"
            session = root / "project" / "session-synthetic"
            session.mkdir(parents=True)
            (session / "session.v4.jsonl.zstd").write_bytes(b"not decoded")
            with patch.dict("os.environ", {"DSH_HOME": directory}), \
                    patch.object(dsh, "_decoder_available", return_value=None), \
                    patch.object(dsh, "_decompressed", side_effect=dsh.DshCompressionUnavailable()):
                adapter = dsh.DshAdapter()
                source = adapter.probe_sources()[0]
                candidate = adapter.discover()[0]
                with self.assertRaises(dsh.DshCompressionUnavailable):
                    adapter.contains_query(candidate, "hello")
            self.assertIn("decoder unavailable", source.notes)

    def test_header_session_prefix_is_stripped_to_match_directory_id(self):
        rows = [
            {"type": "session", "id": "session-6a7f8797-9222-4974-b5cd-4ab7a00249d3",
             "cwd": "/tmp/demo", "delegationDepth": 0},
            {"type": "user/message", "data": {"content": [{"type": "text", "text": "hello"}]}},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_fixture(directory, rows)

            @contextlib.contextmanager
            def plain_reader(_):
                with path.open("rb") as handle:
                    yield handle

            with patch.object(dsh, "_decompressed", plain_reader):
                adapter = dsh.DshAdapter()
                stat = path.stat()
                candidate = SessionCandidate(
                    "dsh", str(path), "6a7f8797-9222-4974-b5cd-4ab7a00249d3", str(path),
                    adapter=adapter, mtime=stat.st_mtime, size_bytes=stat.st_size,
                )
                meta = adapter.peek_meta(candidate)

            self.assertEqual(meta.session_id, "6a7f8797-9222-4974-b5cd-4ab7a00249d3")
            self.assertEqual(meta.short_id, "6a7f8797")

    def test_real_multiframe_zstd_recovers_before_corrupt_tail(self):
        try:
            import zstandard as zstd
        except ImportError:
            self.skipTest("zstandard not installed")
        compressor = zstd.ZstdCompressor()
        frame1 = compressor.compress(
            (json.dumps({"type": "session", "id": "session-abc12345-0000", "cwd": "/tmp/x"}) + "\n").encode()
        )
        frame2 = compressor.compress(
            (json.dumps({"type": "user/message", "data": {"content": [{"type": "text", "text": "hi"}]}}) + "\n").encode()
        )
        with tempfile.TemporaryDirectory() as directory:
            nul_tail = Path(directory) / "nul.v4.jsonl.zstd"
            nul_tail.write_bytes(frame1 + frame2 + b"\x00" * 16)
            self.assertEqual([e["type"] for _, e in dsh._events(nul_tail)], ["session", "user/message"])

            bad_tail = Path(directory) / "bad.v4.jsonl.zstd"
            bad_tail.write_bytes(frame1 + b"\x28\xb5\x2f\xfd\x00\x01\x02")
            self.assertEqual([e["type"] for _, e in dsh._events(bad_tail)], ["session"])


if __name__ == "__main__":
    unittest.main()
