#!/usr/bin/env python3
"""
One-time setup for the voice-over on a fresh machine (Windows, Linux, macOS), CPU only.

    python tools/setup.py            # into the Python that runs this script
    python tools/setup.py --venv     # into viewer/.venv (created if missing); then use .venv's python
    setup.bat                        # Windows shortcut for the first line

It installs CPU-only torch (from download.pytorch.org, ~200 MB instead of the ~2.5 GB CUDA build), then
silero, numpy, omegaconf, cmudict and soundfile, downloads the Silero model named in voice.ini once
(~100 MB, cached by torch, offline afterwards) and checks the transliteration and Node.js.
Safe to run again: pip skips what is already there.
"""
import argparse
import os
import shutil
import subprocess
import sys
import venv

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
TORCH_INDEX = 'https://download.pytorch.org/whl/cpu'
PACKAGES = ['silero', 'numpy', 'omegaconf', 'cmudict', 'soundfile']


def run(cmd, **kw):
    print('>', ' '.join(cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def main():
    ap = argparse.ArgumentParser(description='Install everything the voice-over needs (CPU torch, Silero, ...).')
    ap.add_argument('--venv', action='store_true', help='install into viewer/.venv instead of the current Python')
    ap.add_argument('--no-model', action='store_true', help='do not download the Silero model now')
    args = ap.parse_args()

    if sys.version_info < (3, 9):
        sys.exit(f'Python 3.9+ is needed, this is {sys.version.split()[0]}')
    py = sys.executable
    if args.venv:
        vdir = os.path.join(ROOT, '.venv')
        if not os.path.exists(vdir):
            print(f'creating {vdir}')
            venv.create(vdir, with_pip=True)
        py = os.path.join(vdir, 'Scripts' if os.name == 'nt' else 'bin', 'python.exe' if os.name == 'nt' else 'python')

    run([py, '-m', 'pip', 'install', '--upgrade', 'pip'])
    run([py, '-m', 'pip', 'install', 'torch', '--index-url', TORCH_INDEX])
    run([py, '-m', 'pip', 'install', *PACKAGES])

    # the model and the checks run in the target Python, from the viewer folder
    if not args.no_model:
        code = ('import sys; sys.path.insert(0, "tools"); import voice; c = voice.load_config(); '
                'print("downloading Silero", c["model"], "(once, ~100 MB) ..."); voice.Silero(c["model"], 2); print("model ready")')
        run([py, '-c', code], cwd=ROOT)
    run([py, os.path.join('tools', 'translit.py'), '--selftest'], cwd=ROOT)
    run([py, '-c', 'import soundfile as sf; assert "OPUS" in sf.available_subtypes("OGG"); print("Opus (.ogg) output: ok")'], cwd=ROOT)

    node = shutil.which('node')
    if node:
        run([node, '--version'])
    else:
        print('\nNode.js was not found: install Node 18+ (https://nodejs.org) for tools/add.py, bundle.js and the tests.')
    print('\nDone. Make a voice-over:  ' + ('.venv\\Scripts\\python' if args.venv and os.name == 'nt' else '.venv/bin/python' if args.venv else 'python')
          + ' tools/voice.py <SCENARIO-ID>   (or tools/add.py with a scenario JSON)')


if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError as e:
        sys.exit(f'\nsetup stopped: {" ".join(e.cmd)} exited with {e.returncode}')
