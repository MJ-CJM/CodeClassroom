"""Trusted dispatch gateway. Its Docker access is NEVER mounted/passed to student containers."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
import hmac
import json
import logging
import os
import sqlite3
import threading
import time
from uuid import uuid4

import docker
from docker.types import LogConfig, Ulimit
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from app.config import settings
from app.services.runner import ExecutionPolicy, RunnerError, build_bundle

TOKEN = os.environ.get('SANDBOX_TOKEN', '')
IMAGE = os.environ.get('SANDBOX_IMAGE', '')
SCOPE = os.environ.get('SANDBOX_SCOPE', 'codeclassroom')
try:
    CONCURRENCY = int(os.environ.get('SANDBOX_CONCURRENCY', '4'))
except ValueError:
    raise RuntimeError('SANDBOX_CONCURRENCY must be an integer between 1 and 8') from None
if not 1 <= CONCURRENCY <= 8:
    raise RuntimeError('SANDBOX_CONCURRENCY must be an integer between 1 and 8')
POLICY = ExecutionPolicy.from_settings(settings).snapshot()
DB = '/data/jobs.sqlite3'
pool = ThreadPoolExecutor(max_workers=CONCURRENCY)
lock = threading.Lock()
client = None


@contextmanager
def connection():
    db = sqlite3.connect(DB, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def run_job(token, body):
    container = None
    result, status = None, 'platform_error'
    try:
        with connection() as db:
            db.execute('UPDATE jobs SET status=? WHERE token=?', ('running', token))
        container = client.containers.create(
            IMAGE, user='10001:10001', network_mode='none', read_only=True,
            cap_drop=['ALL'], security_opt=['no-new-privileges:true'],
            mem_limit=POLICY['memory_kib'] * 1024, memswap_limit=POLICY['memory_kib'] * 1024,
            nano_cpus=1_000_000_000, pids_limit=POLICY['processes'],
            tmpfs={'/work': 'rw,noexec,nosuid,nodev,size=134217728,mode=1777',
                   '/tmp': 'rw,noexec,nosuid,nodev,size=33554432,mode=1777'},
            ulimits=[Ulimit(name='nofile', soft=128, hard=128), Ulimit(name='core', soft=0, hard=0)],
            environment={'LANG': 'C.UTF-8'}, stdin_open=True, tty=False,
            labels={'codeclassroom.sandbox': SCOPE, 'codeclassroom.job': token},
            log_config=LogConfig(type='local', config={'max-size': '1m', 'max-file': '1', 'compress': 'false'}),
        )
        # Attach before start, send one bounded frame; no host paths/volumes/secrets.
        stream = container.attach_socket(params={'stdin': 1, 'stream': 1})
        container.start()
        stream._sock.sendall(json.dumps({**body, 'policy': POLICY}, ensure_ascii=False).encode() + b'\n')
        stream.close()
        deadline = time.monotonic() + POLICY['compile_seconds'] + POLICY['wall_seconds'] + 10
        while time.monotonic() < deadline:
            container.reload()
            if container.status in {'exited', 'dead'}:
                break
            time.sleep(.1)
        else:
            container.kill()
            result, status = {'verdict': 'time_limit', 'stderr': '执行超过总时间限制。'}, 'finished'
        if result is None:
            state = container.attrs['State']
            if state.get('OOMKilled'):
                result, status = {'verdict': 'resource_limit', 'stderr': '超出执行内存限制。'}, 'finished'
            else:
                raw = container.logs(stdout=True, stderr=False)
                if len(raw) <= 1024 * 1024 and state.get('ExitCode') == 0:
                    result = json.loads(raw)
                    if result.get('verdict') in {'success', 'compile_error', 'runtime_error', 'time_limit', 'resource_limit'}:
                        status = 'finished'
    except Exception as error:
        # Never log request bodies, source, input, tokens or Docker connection details.
        logging.getLogger(__name__).warning('Sandbox job failed (%s)', type(error).__name__)
        result = None
    finally:
        if container:
            # A failed Docker request does not prove the process stopped. Keep
            # the persisted running status/admission slot until removal is known.
            while True:
                try:
                    container.remove(force=True, v=True)
                    break
                except docker.errors.NotFound:
                    break
                except Exception:
                    time.sleep(1)
        with connection() as db:
            db.execute('UPDATE jobs SET status=?, result=? WHERE token=?', (status, json.dumps(result), token))


@asynccontextmanager
async def lifespan(app):
    global client
    if len(TOKEN) < 32 or not IMAGE.startswith('sha256:') or IMAGE != POLICY['image_digest']:
        raise RuntimeError('Set a strong gateway token and the exact verified sandbox image ID')
    client = docker.from_env(timeout=10)
    client.ping()
    image = client.images.get(IMAGE)
    if image.attrs['Config'].get('User') != '10001:10001':
        raise RuntimeError('Sandbox image must use non-root student UID')
    with connection() as db:
        db.execute('CREATE TABLE IF NOT EXISTS jobs (token TEXT PRIMARY KEY, status TEXT, result TEXT, created REAL)')
        # Restart never re-executes an ambiguous old request. Clear only this gateway's sandboxes.
        for container in client.containers.list(all=True, filters={'label': 'codeclassroom.sandbox=' + SCOPE}):
            container.remove(force=True, v=True)
        db.execute("UPDATE jobs SET status='platform_error', result='null' WHERE status IN ('running','queued')")
        db.execute('DELETE FROM jobs WHERE created < ?', (time.time() - 86400 * 30,))
    yield
    pool.shutdown(wait=True, cancel_futures=True)
    client.close()


app = FastAPI(lifespan=lifespan, docs_url=None, openapi_url=None)


@app.middleware('http')
async def boundary(request: Request, call_next):
    if request.url.path == '/health':
        return await call_next(request)
    if not hmac.compare_digest(request.headers.get('x-auth-token', ''), TOKEN):
        return JSONResponse(status_code=401, content={'detail': 'Unauthorized'})
    if request.method == 'POST':
        size, chunks = 0, []
        async for chunk in request.stream():
            size += len(chunk)
            if size > 8 * 1024 * 1024:
                return JSONResponse(status_code=413, content={'detail': 'Payload too large'})
            chunks.append(chunk)
        request._body = b''.join(chunks)
    return await call_next(request)


@app.get('/health')
def health():
    client.ping()
    return {'status': 'ok'}


@app.get('/configuration')
def configuration():
    return {'policy': POLICY, 'network': 'none', 'read_only': True, 'uid': 10001}


@app.post('/jobs', status_code=201)
async def submit(request: Request):
    try:
        body = await request.json()
        if set(body) != {'snapshot', 'stdin'} or not isinstance(body['stdin'], str) or len(body['stdin'].encode()) > 65536:
            raise ValueError()
        build_bundle(body['snapshot'])
        if body['snapshot'].get('execution_policy') != POLICY:
            raise ValueError()
    except (ValueError, TypeError, KeyError, RunnerError):
        raise HTTPException(422, 'Invalid execution request') from None
    with lock, connection() as db:
        if db.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0] >= CONCURRENCY:
            raise HTTPException(429, 'Execution slots occupied')
        token = uuid4().hex
        db.execute('INSERT INTO jobs VALUES (?,?,?,?)', (token, 'queued', 'null', time.time()))
    pool.submit(run_job, token, body)
    return {'token': token}


@app.get('/jobs/{token}')
def poll(token: str):
    with connection() as db:
        row = db.execute('SELECT status,result FROM jobs WHERE token=?', (token,)).fetchone()
    if not row:
        raise HTTPException(404, 'Unknown job')
    return {'status': row['status'], 'result': json.loads(row['result'])}
