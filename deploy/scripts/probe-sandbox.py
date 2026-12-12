"""Feed to `docker compose exec -T worker python -` before enabling Java execution.

Uses generated source only, creates no business accounts/projects/submissions.
Runs against the configured gateway with the exact frozen image and limits.
"""
import json
import time

from app.config import settings
from app.services.runner import ExecutionPolicy, make_runner

config = settings.model_copy(update={'runner_verified': True})
runner = make_runner(config)
policy = ExecutionPolicy.from_settings(config).snapshot()

cases = [
    ('Java17', 'System.out.println(Runtime.version().feature());', 'success', '17\n'),
    ('network isolation', 'try { new java.net.Socket().connect(new java.net.InetSocketAddress("169.254.169.254",80),500); System.out.print("UNSAFE"); } catch(java.io.IOException e) { System.out.println("blocked"); }', 'success', 'blocked\n'),
    ('no credentials/socket', 'System.out.println(System.getenv("DATABASE_URL")==null && System.getenv("SANDBOX_TOKEN")==null && !new java.io.File("/var/run/docker.sock").exists());', 'success', 'true\n'),
    ('supervisor protection', 'try { java.nio.file.Files.writeString(java.nio.file.Path.of("/proc/1/fd/1"),"UNSAFE"); } catch(java.io.IOException e) { System.out.println("blocked"); }', 'success', 'blocked\n'),
    ('loop limit', 'while(true) {}', 'time_limit', None),
    ('output limit', 'while(true) System.out.print("0123456789");', 'resource_limit', None),
]

for name, body, verdict, output in cases:
    snapshot = {'toolchain': 'java17', 'source_root': 'src', 'main_class': 'Main', 'execution_policy': policy,
                'nodes': [{'path': 'src', 'kind': 'directory'}, {'path': 'src/Main.java', 'kind': 'file',
                          'content': 'public class Main { public static void main(String[] a) throws Exception { ' + body + ' } }'}]}
    token = runner.submit(snapshot, '')
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        result = runner.poll(token)
        if result is not None:
            if result['verdict'] != verdict or (output is not None and result.get('stdout') != output):
                raise SystemExit('Sandbox probe FAILED: ' + name)
            print(json.dumps({'probe': name, 'status': 'PASS'}), flush=True)
            break
        time.sleep(.2)
    else:
        raise SystemExit('Sandbox probe timed out: ' + name)
runner.close()
