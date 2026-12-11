"""Build source-only handoff on Windows, or deployable Linux ZIP with --linux."""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
SOURCES = ['cloud_handler.py', 'batch_claim.py', 'jingan.py', 'claim.py',
           'priority_dispatch.py', 'process_lock.py', 'rules.json', 'requirements.txt']


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--linux', action='store_true')
    args = parser.parse_args()
    if args.linux and sys.platform != 'linux':
        parser.error('Build dependencies on Linux, never package Windows native libraries for FC')
    output = ROOT / 'dist'
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='jingan-build-') as temporary:
        stage = Path(temporary)
        if args.linux:
            subprocess.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check',
                            '-r', str(ROOT / 'requirements.txt'), '-t', str(stage)], check=True)
        name = 'function.zip' if args.linux else 'jingan-cloud-source.zip'
        with zipfile.ZipFile(output / name, 'w', zipfile.ZIP_DEFLATED) as archive:
            for path in stage.rglob('*'):
                if path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc':
                    archive.write(path, path.relative_to(stage).as_posix())
            files = SOURCES if args.linux else SOURCES + [
                'build_package.py', 'prepare_config.py', 's.yaml', 'README.md',
                'oss-policy.example.json', 'fc-settings.json', 'refresh_capture.py',
                'Start-SessionRefresh.ps1', 'Stop-SessionRefresh.ps1', 'WindowsProxy.ps1',
                'report_handler.py', 'report-read-policy.json', 'CLOUD-REPORT-PLAN.md',
                'SERIAL-SCHEDULING.md']
            for name in files:
                archive.write(ROOT / name, name)
            if not args.linux:
                for path in sorted((ROOT / 'tests').glob('test_*.py')):
                    archive.write(path, path.relative_to(ROOT).as_posix())
                for name in ['test_cloud.py', 'test_refresh_capture.py']:
                    archive.write(ROOT / name, name)
        print(output / ('function.zip' if args.linux else 'jingan-cloud-source.zip'))


if __name__ == '__main__':
    main()
