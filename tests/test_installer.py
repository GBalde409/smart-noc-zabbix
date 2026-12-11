"""Exercise the installer's real shell preflight without root or host changes."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class InstallerPreflight(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.p = Path(self.tmp.name)
        self.smartctl = self.p / 'smartctl'
        self.response = self.p / 'response.json'
        self.calls = self.p / 'calls.json'
        # smartctl 7.3 handles options sequentially and returns immediately on -V.
        # A JSON flag placed after -V is never processed (upstream smartctl.cpp).
        self.smartctl.write_text('#!' + sys.executable + '\n' + '''import json, os, sys
from pathlib import Path
args = sys.argv[1:]
Path(os.environ['PREFLIGHT_CALLS']).write_text(json.dumps(args))
response = json.loads(Path(os.environ['PREFLIGHT_RESPONSE']).read_text())
json_mode = False
for arg in args:
    if arg == '-j':
        json_mode = True
    elif arg == '-V':
        print(response.get('stdout', json.dumps(response.get('data', {})))
              if json_mode else 'smartctl 7.3 2022-02-28 r5338')
        print(response.get('stderr', ''), file=sys.stderr)
        sys.exit(response.get('exit', 0))
sys.exit(1)
''')
        self.smartctl.chmod(0o755)
        # Replace root identity only in this isolated subprocess; no install stage
        # is executed. Absolute executable paths point to fixtures/current Python.
        (self.p / 'id').write_text('#!/bin/sh\necho 0\n')
        (self.p / 'id').chmod(0o755)
        source = (ROOT / 'instalar_smart_noc.sh').read_text()
        marker = '\n# Fim da verificação de versão;'
        self.assertIn(marker, source)
        preflight = source.split(marker, 1)[0] + '\n'
        preflight = preflight.replace('/usr/sbin/smartctl', str(self.smartctl))
        preflight = preflight.replace('/usr/bin/python3', sys.executable)
        self.script = self.p / 'preflight.sh'
        self.script.write_text(preflight)

    def run_preflight(self, response):
        self.response.write_text(json.dumps(response))
        result = subprocess.run(['sh', str(self.script)], capture_output=True,
                                text=True, timeout=10, env={
                                    **os.environ, 'PATH': str(self.p) + ':' + os.environ['PATH'],
                                    'PREFLIGHT_RESPONSE': str(self.response),
                                    'PREFLIGHT_CALLS': str(self.calls)})
        self.assertNotIn('Traceback', result.stderr)
        return result

    def test_smartctl_73_version_check_succeeds(self):
        result = self.run_preflight({'data': {'smartctl': {'version': [7, 3]}}})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('smartctl 7.3', result.stdout)

    def test_newer_versions_are_accepted(self):
        for version in ([7, 4], [7, 5, 1], [8, 0]):
            with self.subTest(version=version):
                result = self.run_preflight({'data': {'smartctl': {'version': version}}})
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_old_version_is_rejected_with_clear_message(self):
        result = self.run_preflight({'data': {'smartctl': {'version': [7, 2]}}})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Requer smartmontools 7.3', result.stderr)
        self.assertIn('encontrado 7.2', result.stderr)

    def test_empty_or_text_output_is_reported_without_traceback(self):
        for output in ('', 'smartctl 7.3 2022-02-28 r5338'):
            with self.subTest(output=output):
                result = self.run_preflight({'stdout': output})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Resposta de versão inválida', result.stderr)

    def test_missing_or_invalid_version_is_rejected(self):
        for data in ({}, [], {'smartctl': {'version': []}},
                     {'smartctl': {'version': ['7', '3']}},
                     {'smartctl': {'version': [True, 3]}}):
            with self.subTest(data=data):
                result = self.run_preflight({'data': data})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Resposta de versão inválida', result.stderr)

    def test_command_failure_preserves_exit_code_and_stderr(self):
        result = self.run_preflight({'exit': 1, 'stderr': 'fixture execution error'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('saída 1', result.stderr)
        self.assertIn('fixture execution error', result.stderr)


if __name__ == '__main__':
    unittest.main()
