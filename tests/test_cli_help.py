import pathlib
import re
import subprocess
import sys
import unittest

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / "scripts"


class Help(unittest.TestCase):
    # argparse %-formats help text again when printing it, and Python 3.14 does so as each
    # flag is declared: a help string already %-formatted needs %%%% for one literal %.
    def test_every_command_prints_its_help(self):
        for script in sorted(SCRIPTS.glob("*.py")):
            text = script.read_text()
            if "argparse" not in text:
                continue
            for cmd in [None, *sorted(set(re.findall(r'add_parser\("([a-z][a-z-]*)"', text)))]:
                argv = [sys.executable, str(script), *([cmd] if cmd else []), "--help"]
                with self.subTest(script=script.name, cmd=cmd):
                    out = subprocess.run(argv, capture_output=True, text=True, timeout=60)
                    self.assertEqual(out.returncode, 0, out.stderr[-500:])


if __name__ == "__main__":
    unittest.main()
