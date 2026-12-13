"""Tests for live output forwarding in the established isolated runner."""
import os
import sys
import unittest

from backend.checks import Problem, stream_process


class StreamProcessTests(unittest.TestCase):
    def test_forwards_stdout_and_stderr_without_losing_receipt_bytes(self):
        chunks = []
        result = stream_process(
            [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr)"],
            ".", {"PATH": os.defpath}, lambda stream, chunk: chunks.append((stream, chunk)),
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"out\n")
        self.assertEqual(result.stderr, b"err\n")
        self.assertEqual({name for name, _ in chunks}, {"stdout", "stderr"})

    def test_evidence_callback_failure_invalidates_execution(self):
        def fail(_stream, _chunk):
            raise RuntimeError("database unavailable")
        with self.assertRaisesRegex(Problem, "could not be persisted"):
            stream_process([sys.executable, "-c", "print('out')"], ".", {"PATH": os.defpath}, fail)


if __name__ == "__main__":
    unittest.main()
