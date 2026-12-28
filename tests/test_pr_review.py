"""Read-only patch tests against a fresh, disposable demo repository."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from backend.pr_review import patch, Selection
from backend.repository import Repository, Problem


class PatchTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        subprocess.run([sys.executable, "-m", "fixtures.create_demo"], check=True,
                       env={**os.environ, "BRANCHVOICE_DATA":tmp},capture_output=True)
        self.root = Path(tmp)/"demo"/"forecast-demo"
        state = Repository(str(self.root)).inspect("main",True)
        self.args = dict(path=str(self.root),base="main",commit=state["commit"],
                         merge_base=state["merge_base"],include_working=True)

    def preview(self,name,**extra):
        return patch(Selection(**{**self.args,**extra}, file=name))

    def test_one_file(self):
        content = self.preview("forecast.json",include_working=False)["patch"]
        self.assertIn("1, 6, 12",content)
        self.assertNotIn("README.md",content)

    def test_untracked_hidden(self):
        self.assertFalse(self.preview("notes.md")["patch"])

    def test_reject_unlisted_files(self):
        for name in ("../file",":(glob)*",".git/config","*"):
            with self.assertRaises(Problem):
                self.preview(name)

    def test_working_tree_scope(self):
        self.assertIn("Available windows",self.preview("README.md")["patch"])
        with self.assertRaises(Problem):
            self.preview("README.md",include_working=False)

    def test_stale_revision(self):
        with self.assertRaises(Problem):
            self.preview("forecast.json",commit="0"*40)

    def test_binary(self):
        (self.root/"README.md").write_bytes(b"\x00\x01")
        self.assertIn("Binary",self.preview("README.md")["note"])

    def test_clipped(self):
        (self.root/"README.md").write_text("a"*140000)
        result = self.preview("README.md")
        self.assertLessEqual(len(result["patch"]),120000)
        self.assertIn("limited",result["note"])
