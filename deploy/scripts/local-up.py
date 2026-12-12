#!/usr/bin/env python3
"""Build and deploy the local classroom, preserving its database and accounts."""
from pathlib import Path
import os
import re
import secrets
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
ENV = ROOT / '.env'


def run(arguments, **kwargs):
    return subprocess.run(arguments, cwd=ROOT, check=True, **kwargs)


def value(key):
    match = re.search(r'^' + re.escape(key) + r'=(.*)$', ENV.read_text(), re.M)
    return match.group(1).strip() if match else ''


def set_value(key, text):
    source = ENV.read_text()
    pattern = r'^' + re.escape(key) + r'=.*$'
    if re.search(pattern, source, re.M):
        source = re.sub(pattern, key + '=' + text, source, flags=re.M)
    else:
        source += '\n' + key + '=' + text + '\n'
    with tempfile.NamedTemporaryFile(mode='w', prefix='.env.', dir=ROOT, delete=False) as temporary:
        temporary.write(source)
    os.replace(temporary.name, ENV)


if not ENV.exists():
    volumes = run(['docker', 'volume', 'ls', '--filter', 'label=com.docker.compose.project=codeclassroom', '--format', '{{.Name}}'], capture_output=True, text=True)
    if volumes.stdout.strip():
        raise SystemExit('Existing classroom volumes found. Restore the original .env before deploying; no data was changed.')
    ENV.touch(mode=0o600)
    ENV.write_text((ROOT / '.env.example').read_text())
    set_value('POSTGRES_PASSWORD', secrets.token_hex(24))
ENV.chmod(0o600)
if not value('POSTGRES_PASSWORD'):
    raise SystemExit('Existing .env has no database password. Supply the ORIGINAL password for any existing volume.')
if not value('SANDBOX_TOKEN'):
    set_value('SANDBOX_TOKEN', secrets.token_hex(32))

compose = ['docker', 'compose', '--env-file', str(ENV)]
run([*compose, '-f', 'compose.yaml', 'build', 'api', 'frontend'])
run(['docker', 'build', '-f', 'executor/Sandbox.Dockerfile', '-t', 'codeclassroom-sandbox:local', '.'])
image = run(['docker', 'image', 'inspect', 'codeclassroom-sandbox:local', '--format', '{{.Id}}'], capture_output=True, text=True).stdout.strip()
set_value('SANDBOX_IMAGE', image)
set_value('COMPOSE_FILE', 'compose.yaml:compose.sandbox.yaml')
set_value('RUNNER_VERIFIED', 'false')
run([*compose, 'build', 'executor'])
run([*compose, 'up', '-d', '--no-build', '--wait'])
run([*compose, 'exec', '-T', 'worker', 'python', '-'], input=(ROOT / 'deploy/scripts/probe-sandbox.py').read_text(), text=True)
set_value('RUNNER_VERIFIED', 'true')
run([*compose, 'up', '-d', '--no-deps', '--no-build', '--wait', 'api', 'worker'])
print('Local classroom deployed. Existing accounts and teaching data are preserved.')
print('Open http://localhost:' + (value('HTTP_PORT') or '8080'))
