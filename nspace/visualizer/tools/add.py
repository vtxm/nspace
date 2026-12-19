#!/usr/bin/env python3
"""
One command to add or update a scenario: validate it, save it (with the code of a diff) and make its voice-over.
Made to be called by an agent (or by hand) with nothing but JSON.

    python tools\\add.py my-scenario.json                 # a file
    python tools\\add.py - < my-scenario.json             # stdin
    type my.json | python tools\\add.py -                 # Windows pipe

Input is either a scenario (the execviz/1 object) or an envelope with options:

    {"scenario": {...}, "voice": true, "speaker": "kseniya", "effect": "none", "overwrite": false}

Options in the envelope and on the command line (--no-voice, --speaker, --effect, --overwrite) are the same;
the command line wins. The voice is made by default; speaker/effect/model default to voice.ini.

stdout gets exactly one JSON object (progress goes to stderr):

    {"ok": true, "id": "BUG-1", "file": "scenarios/BUG-1.json", "created": true, "steps": 5,
     "errors": [], "warnings": [], "voice": {"ok": true, "speaker": "kseniya", "seconds": 61.2, "dir": "audio/BUG-1"}}

Exit code: 0 all done; 1 invalid scenario (nothing written); 2 the file exists and differs (pass overwrite);
3 the scenario is saved but the voice failed (see voice.error, e.g. torch is not installed).
"""
import argparse
import contextlib
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
ROOT = os.path.abspath(os.path.join(HERE, '..'))
# the scenarios and their voice-over: EXECVIZ_DATA (nspace: the user's data folder), else next to the player
DATA = os.path.abspath(os.environ.get('EXECVIZ_DATA') or ROOT)
ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$')
ENVELOPE = {'scenario', 'voice', 'speaker', 'effect', 'overwrite'}


def node(script, stdin=None):
    r = subprocess.run(['node', os.path.join(HERE, script)], input=stdin, capture_output=True, text=True, encoding='utf-8', cwd=ROOT,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))  # nspace: no console window
    return r.returncode, r.stdout, r.stderr


def node_args(script, *args):
    r = subprocess.run(['node', os.path.join(HERE, script), *args], capture_output=True, text=True, encoding='utf-8', cwd=ROOT,
                       env={**os.environ, 'EXECVIZ_DATA': DATA}, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return r.returncode, r.stdout, r.stderr


def run(argv):
    ap = argparse.ArgumentParser(description='Validate + save + voice one execviz scenario; prints a JSON result.')
    ap.add_argument('input', help="scenario JSON file, or - for stdin")
    ap.add_argument('--no-voice', action='store_true', help='do not make the voice-over')
    ap.add_argument('--speaker')
    ap.add_argument('--effect')
    ap.add_argument('--overwrite', action='store_true', help='replace an existing scenario file with the same id')
    ap.add_argument('--dry-tone', action='store_true', help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    out = {'ok': False, 'id': None, 'file': None, 'created': False, 'steps': 0, 'errors': [], 'warnings': [], 'voice': None}

    try:
        raw = sys.stdin.read() if args.input == '-' else open(args.input, encoding='utf-8-sig').read()
        data = json.loads(raw.lstrip('﻿'))
    except Exception as e:  # noqa: BLE001 - reported to the caller
        out['errors'] = [f'input: {e}']
        return out, 1
    opts = {}
    if isinstance(data, dict) and 'scenario' in data and set(data) <= ENVELOPE:
        opts, data = {k: v for k, v in data.items() if k != 'scenario'}, data['scenario']
    want_voice = not args.no_voice and opts.get('voice', True) is not False
    overwrite = args.overwrite or opts.get('overwrite') is True

    # 1. validate with the same compiler the viewer uses
    text = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
    code, so, se = node('validate.js', text)
    try:
        v = json.loads(so)
    except ValueError:
        out['errors'] = ['validator failed: ' + (se or so).strip()[:500]]
        return out, 1
    out.update(id=v['id'], steps=v['steps'], errors=v['errors'], warnings=v['warnings'])
    if not v['ok']:
        return out, 1
    sid = v['id']
    if not sid or not ID_RE.match(sid):
        out['errors'] = ['scenario: "id" is required for saving: letters, digits, ".", "_", "-" (e.g. "BUG-1")']
        return out, 1

    # 2. save scenarios/<id>.json (never silently replace a different scenario)
    os.makedirs(os.path.join(DATA, 'scenarios'), exist_ok=True)
    rel = f'scenarios/{sid}.json'
    path = os.path.join(DATA, rel)
    out['file'] = rel
    if os.path.exists(path):
        with open(path, encoding='utf-8') as fh:
            old = fh.read()
        try:
            same = json.loads(old) == data
        except ValueError:
            same = False
        if not same and not overwrite:
            out['errors'] = [f'{rel} already exists with different content; send "overwrite": true to replace it']
            return out, 2
    else:
        out['created'] = True
    others = []
    for f in os.listdir(os.path.join(DATA, 'scenarios')):
        if f.endswith('.json') and f != f'{sid}.json':
            try:
                with open(os.path.join(DATA, 'scenarios', f), encoding='utf-8') as fh:
                    if json.load(fh).get('id') == sid:
                        others.append(f)
            except (ValueError, OSError):
                pass
    if others:
        out['warnings'].append(f'another file has the same id: {", ".join(others)}')
    with open(path, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(text)

    # 3. a diff: its code next to it (scenarios/<id>.src.js), for the player's code view
    code, so, se = node_args('srcfile.js', sid)
    if code:
        out['warnings'].append('code of the diff: ' + (se or so).strip()[:500])
    out['ok'] = True

    # 4. voice-over
    if not want_voice:
        return out, 0
    try:
        import voice  # noqa: E402 - needs numpy; only when the voice is wanted
        cfg = voice.load_config()
    except (ImportError, SystemExit) as e:
        out['voice'] = {'ok': False, 'dir': f'audio/{sid}', 'error': f'{type(e).__name__}: {e}'}
        return out, 3
    va = argparse.Namespace(speaker=args.speaker or opts.get('speaker') or cfg['speaker'],
                            effect=args.effect or opts.get('effect') or cfg['effect'],
                            model=cfg['model'], rate=cfg['rate'], format=cfg['format'], listen=None,
                            engine='silero', voice=cfg.get('voice'), variant=None)
    out['voice'] = {'ok': False, 'speaker': va.speaker, 'effect': va.effect, 'dir': f'audio/{sid}'}
    if va.speaker not in voice.SPEAKERS or va.effect not in voice.EFFECTS:
        out['voice']['error'] = f'speaker must be one of {voice.SPEAKERS}, effect one of {voice.EFFECTS}'
        return out, 3
    try:
        with contextlib.redirect_stdout(sys.stderr):
            tts = voice.DryTone() if args.dry_tone else voice.Silero(va.model, max(1, (os.cpu_count() or 2) - 1))
            meta = voice.voice_scenario(tts, data, va)
        out['voice'].update(ok=True, seconds=round(sum(s['dur'] for s in meta['steps']), 1))
        return out, 0
    except Exception as e:  # noqa: BLE001 - torch missing, model download blocked, ...
        out['voice']['error'] = f'{type(e).__name__}: {e}'
        return out, 3


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):  # Windows consoles default to cp1251/cp866
        try:
            stream.reconfigure(encoding='utf-8')
        except (AttributeError, ValueError):
            pass
    try:
        out, code = run(sys.argv[1:])
    except SystemExit as e:  # argparse / voice.ini errors: still answer in JSON
        if e.code in (0, None):
            raise
        out, code = {'ok': False, 'errors': [str(e.code) if not isinstance(e.code, int) else 'bad arguments (see --help)']}, 1
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + '\n')
    sys.exit(code)


if __name__ == '__main__':
    main()
