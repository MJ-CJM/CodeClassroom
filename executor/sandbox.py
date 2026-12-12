"""Runs INSIDE a disposable container. Receives bounded JSON over stdin, never a shell script."""
import ctypes
import json
import math
import os
from pathlib import Path
import resource
import selectors
import shutil
import signal
import subprocess
import sys
import time


def execute(command, stdin, *, seconds, cpu, output_bytes):
    def cpu_usage():
        values = dict(line.split() for line in Path('/sys/fs/cgroup/cpu.stat').read_text().splitlines())
        return int(values['usage_usec']) / 1_000_000

    def limits():
        resource.setrlimit(resource.RLIMIT_CPU, (math.ceil(cpu), math.ceil(cpu) + 1))
        resource.setrlimit(resource.RLIMIT_FSIZE, (1024 * 1024, 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
    with open('/tmp/stdin', 'wb+') as input_file:
        input_file.write(stdin.encode())
        input_file.seek(0)
        initial_cpu = cpu_usage()
        process = subprocess.Popen(command, stdin=input_file, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   start_new_session=True, preexec_fn=limits,
                                   env={'PATH': '/opt/java/openjdk/bin:/usr/bin:/bin', 'HOME': '/work', 'LANG': 'C.UTF-8'})
        streams = {"stdout": bytearray(), "stderr": bytearray()}
        selector = selectors.DefaultSelector()
        for name in streams:
            pipe = getattr(process, name)
            os.set_blocking(pipe.fileno(), False)
            selector.register(pipe, selectors.EVENT_READ, name)
        deadline = time.monotonic() + seconds
        reason = None
        try:
            while selector.get_map() or process.poll() is None:
                if time.monotonic() >= deadline or cpu_usage() - initial_cpu >= cpu:
                    reason = 'time_limit'
                    break
                for key, _ in selector.select(min(.05, max(0, deadline - time.monotonic()))):
                    chunk = os.read(key.fileobj.fileno(), 8192)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    buffer = streams[key.data]
                    remaining = output_bytes - len(buffer)
                    buffer.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        reason = 'resource_limit'
                        break
                if reason:
                    break
            if reason or process.poll() is None:
                # Also terminate descendants that inherited output pipes after main exited.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            code = process.wait(timeout=2)
            if not reason and code in {-signal.SIGXCPU, -signal.SIGKILL}:
                reason = 'time_limit'
            return code, {key: bytes(value).decode('utf-8', 'replace') for key, value in streams.items()}, reason
        finally:
            selector.close()
            for name in streams:
                getattr(process, name).close()


def main():
    # json.readline gives one frame and does not wait for Docker stdin EOF.
    line = sys.stdin.buffer.readline(8 * 1024 * 1024 + 1)
    if len(line) > 8 * 1024 * 1024:
        raise ValueError('oversized payload')
    body = json.loads(line)
    snapshot, policy = body['snapshot'], body['policy']
    os.chdir('/work')
    for node in snapshot['nodes']:
        path = Path(node['path'])
        if path.is_absolute() or '..' in path.parts or path.parts[0] == '.codeclassroom':
            raise ValueError('invalid path')
        if node['kind'] == 'directory':
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(node.get('content', ''), encoding='utf-8')
    root = Path(snapshot.get('source_root', 'src'))
    resources = [Path(node['path']) for node in snapshot['nodes'] if node['kind'] == 'file'
                 and Path(node['path']).is_relative_to(root)
                 and Path(node['path']).suffix.lower() not in {'.java', '.class', '.jar', '.zip'}]
    sources = sorted('./' + str(path) for path in root.rglob('*.java') if path.is_file())
    if not sources:
        return {'verdict': 'compile_error', 'compile_output': '源码目录下没有 Java 文件。'}
    target = Path('.codeclassroom/classes')
    target.mkdir(parents=True)
    code, logs, reason = execute(['javac', '-J-Xmx256m', '-J-XX:ActiveProcessorCount=2', '-encoding', 'UTF-8',
                                 '-proc:none', '-d', str(target), *sources], '', seconds=policy['compile_seconds'],
                                cpu=policy['compile_seconds'], output_bytes=policy['compile_output_bytes'] // 2)
    if code or reason:
        return {'verdict': reason or 'compile_error', 'compile_output': logs['stdout'] + logs['stderr']}
    for path in resources:
        resource_path = target / path.relative_to(root)
        resource_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, resource_path)
    code, logs, reason = execute(['java', '-Xmx256m', '-Xss512k', '-XX:ActiveProcessorCount=2',
                                 '-XX:+DisableAttachMechanism', '-Dfile.encoding=UTF-8', '-Djava.io.tmpdir=/tmp',
                                 '-cp', str(target), snapshot['main_class']], body['stdin'],
                                seconds=policy['wall_seconds'], cpu=policy['cpu_seconds'], output_bytes=policy['stream_bytes'])
    return {'verdict': reason or ('success' if code == 0 else 'runtime_error'), **logs}


if __name__ == '__main__':
    # Same-UID Java code must not open the supervisor's /proc/PID/fd handles
    # and bypass bounded output capture. This flag also blocks ptrace access.
    if ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE
        raise SystemExit('Cannot protect supervisor')
    try:
        result = main()
        # Invalid UTF-8 replacement characters can expand the byte count; bound again.
        for key, maximum in [('stdout', 32768), ('stderr', 32768), ('compile_output', 65536)]:
            if key in result:
                safe = result[key].replace('\x00', '\ufffd').encode('utf-8', 'replace')
                if len(safe) > maximum:
                    result['verdict'] = 'resource_limit'
                result[key] = safe[:maximum].decode('utf-8', 'ignore')
        print(json.dumps(result, ensure_ascii=False), flush=True)
    except Exception:
        print(json.dumps({'verdict': 'runtime_error', 'stderr': '执行环境无法处理该项目。'}), flush=True)
