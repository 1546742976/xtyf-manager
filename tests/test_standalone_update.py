import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from deploy import update_release


class UpdateTests(unittest.TestCase):
    def test_oneshot_transitions_are_busy(self):
        with patch.object(subprocess, 'run') as run:
            run.return_value.returncode = 3
            for state in ('activating', 'deactivating', 'inactive', 'failed'):
                run.return_value.stdout = state + '\n'
                self.assertEqual(update_release.unit_active('rm-mail.service'),
                                 state in ('activating', 'deactivating'))

    def test_writer_drain_and_timeout(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(update_release.time, 'sleep') as sleep:
            proc = Path(tmp) / '123'
            proc.mkdir()
            (proc / 'cmdline').write_bytes(b'python')
            (proc / 'comm').write_text('python')
            with patch.object(update_release, 'APP', (proc / 'cwd').resolve()), \
                    patch.object(Path, 'glob', side_effect=[[proc], []]):
                update_release.wait_for_writers()
                sleep.assert_called_once_with(0.5)
            with patch.object(update_release, 'APP', (proc / 'cwd').resolve()), \
                    patch.object(Path, 'glob', return_value=[proc]), \
                    self.assertRaisesRegex(RuntimeError, '123 .*python'):
                update_release.wait_for_writers()

    def test_reuse_only_verified_prepared_environment(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(update_release, 'run') as run, \
                patch.object(update_release, 'APP', Path(tmp) / 'app'):
            marker = Path(tmp) / 'marker'
            env = Path(tmp) / 'rm-progress-venv-20261214-112500-123456'
            env.mkdir()
            marker.write_text(env.name)
            account = type('Account', (), {'pw_uid': 1000, 'pw_gid': 1000})
            self.assertEqual(update_release.prepared_environment(marker, account), env)
            self.assertEqual(run.call_args.kwargs['user'], 1000)
            run.side_effect = subprocess.CalledProcessError(1, 'pip')
            self.assertIsNone(update_release.prepared_environment(marker, account))
            marker.unlink()
            self.assertIsNone(update_release.prepared_environment(marker, account))

    def test_retry_only_network_errors(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'mkdir'), \
                patch.object(update_release.time, 'sleep'), patch.object(update_release, '_install_once') as install:
            errors = iter(['connection reset', 'invalid requirement'])

            def fail(args, log, deadline, lines):
                lines.append(next(errors))
                raise subprocess.CalledProcessError(1, args)

            install.side_effect = fail
            with self.assertRaises(subprocess.CalledProcessError):
                update_release.install_dependencies('python', 'requirements.txt', Path(tmp) / 'pip.log')
            self.assertEqual(install.call_count, 2)
            first, second = install.call_args_list
            self.assertEqual(first.args[:3], second.args[:3])

    @unittest.skipUnless(sys.platform == 'linux', 'Linux deployment launcher')
    def test_standalone_archive_paths(self):
        script = Path(__file__).resolve().parents[1] / 'deploy/update.sh'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sudo = root / 'sudo'
            sudo.write_text('#!/bin/sh\nexec "$@"\n')
            sudo.chmod(0o700)
            env = {**os.environ, 'HOME': tmp, 'PATH': tmp + ':' + os.environ['PATH']}
            archive = root / 'xtyf-manager-test build.tar.gz'
            with tarfile.open(archive, 'w:gz') as tar:
                for name, data in [('release-manifest.json', b'{}'),
                                   ('deploy/update_release.py', b'import sys; print(sys.argv[1])')]:
                    info = tarfile.TarInfo('release/' + name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            checksum = Path(str(archive) + '.sha256')
            checksum.write_text(hashlib.sha256(archive.read_bytes()).hexdigest() + '  old.tar.gz\n')
            sub = root / 'sub'
            sub.mkdir()
            for cwd, path in [(root, './' + archive.name), (sub, '../' + archive.name), (sub, str(archive))]:
                result = subprocess.check_output(['bash', script, path, 'forwarded'], cwd=cwd, env=env, text=True)
                self.assertIn('\nforwarded\n', result)
            releases = root / 'progress_releases'
            archive.rename(releases / archive.name)
            checksum = checksum.rename(releases / checksum.name)
            subprocess.run(['bash', script, archive.name, 'forwarded'], cwd=sub, env=env, check=True)
            checksum.write_text('0' * 64)
            self.assertNotEqual(subprocess.run(['bash', script, archive.name, 'forwarded'], cwd=root, env=env).returncode, 0)
