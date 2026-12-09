"""Integration test for the public CLI and example project."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class ExampleTest(unittest.TestCase):
    def test_trial(self):
        package = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "sample"
            shutil.copytree(package / "example", root)

            def run(*command):
                subprocess.run(command, cwd=root, check=True, stdout=subprocess.PIPE)

            run("git", "init", "-q")
            run("git", "add", ".")
            run("git", "-c", "user.name=Example", "-c", "user.email=example@example.invalid",
                "commit", "-qm", "Initial example")
            tool = [sys.executable, str(package / "codepruner.py")]
            run(sys.executable, "configure.py")
            run(*tool, "analyze", "--out", "report")
            run(*tool, "trial", "--symbol", "src/main.cpp:1", "--out", "first")
            run(*tool, "trial", "--patch", "first/candidate.patch", "--out", "second")
            for folder in ("first", "second"):
                record = json.loads((root / folder / "result.json").read_text())
                self.assertEqual(record["status"], "ready_for_review")
            run("git", "diff", "--exit-code", "HEAD")


if __name__ == "__main__":
    unittest.main()
