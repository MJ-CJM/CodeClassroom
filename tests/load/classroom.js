// Run only against a disposable class with dedicated student accounts.
// k6 run -e BASE_URL=http://localhost:8080 -e ASSIGNMENT_ID=... -e ACCOUNTS_FILE=... tests/load/classroom.js
import http from 'k6/http';
import { check, fail, sleep } from 'k6';
import { SharedArray } from 'k6/data';
import { Trend, Rate } from 'k6/metrics';

const accounts = new SharedArray('students', () => JSON.parse(open(__ENV.ACCOUNTS_FILE || './accounts.local.json')));
const base = (__ENV.BASE_URL || 'http://localhost:8080').replace(/\/$/, '');
// A containerized k6 may reach the host via host.docker.internal while the
// application's allowlist uses its browser-facing origin.
const origin = (__ENV.ORIGIN || base).replace(/\/$/, '');
const assignment = __ENV.ASSIGNMENT_ID;
const saveOnly = __ENV.SAVE_ONLY === 'true';
const students = Number(__ENV.STUDENTS || accounts.length);
const queueTime = new Trend('queue_wait_ms', true);
const totalTime = new Trend('execution_total_ms', true);
const gradingTime = new Trend('grading_total_ms', true);
const operationFailures = new Rate('operation_failures');
const expectedOutput = __ENV.EXPECTED_STDOUT;

export const options = {
  scenarios: { classroom: { executor: 'per-vu-iterations', vus: students, iterations: 1, maxDuration: '8m' } },
  summaryTrendStats: ['avg', 'p(50)', 'p(95)', 'p(99)', 'max'],
  thresholds: {
    operation_failures: ['rate==0'],
    ...(saveOnly ? {} : {
      execution_total_ms: [`p(95)<${Number(__ENV.RUN_P95_MS || 120000)}`],
      grading_total_ms: [`p(95)<${Number(__ENV.GRADE_P95_MS || 180000)}`],
    }),
  },
};

function request(method, path, body) {
  const response = http.request(method, base + '/api' + path, body === undefined ? null : JSON.stringify(body), {
    headers: { 'Content-Type': 'application/json', Origin: origin },
    tags: { operation: path.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id') },
    timeout: '30s',
  });
  const okay = check(response, { 'request accepted': (r) => r.status >= 200 && r.status < 300 });
  operationFailures.add(!okay);
  if (!okay) fail(`Operation failed: ${method} ${path}, HTTP ${response.status}`);
  return response.status === 204 ? null : response.json();
}

export function setup() {
  if (!assignment) throw new Error('ASSIGNMENT_ID must identify a disposable published assignment');
  if (!Number.isInteger(students) || students < 1) throw new Error('STUDENTS must be a positive integer');
  if (students > accounts.length) throw new Error('Need one distinct account per concurrent student');
  if (new Set(accounts.map((a) => a.username)).size !== accounts.length) throw new Error('Accounts must be distinct');
  const health = http.get(base + '/api/health');
  if (health.status !== 200) throw new Error('API is unhealthy');
  if (!saveOnly && !health.json('runner_enabled')) throw new Error('Real runner disabled. Use SAVE_ONLY=true for business-only testing');
}

function verify(condition, description) {
  const okay = check(condition, { [description]: (value) => value === true });
  operationFailures.add(!okay);
  if (!okay) fail(description);
}

function recordTimes(run) {
  const started = Date.parse(run.created_at);
  const finished = Date.parse(run.finished_at);
  verify(Number.isFinite(started) && Number.isFinite(finished) && finished >= started, 'terminal timestamps are valid');
  const tags = { mode: run.mode };
  if (run.started_at) queueTime.add(Date.parse(run.started_at) - started, tags);
  else queueTime.add(finished - started, { ...tags, never_claimed: 'true' });
  if (run.mode === 'manual') totalTime.add(finished - started);
  else gradingTime.add(finished - started);
}

export default function () {
  const account = accounts[__VU - 1];
  const user = request('POST', '/auth/login', account);
  if (user.must_change_password) fail('Prepare dedicated accounts and complete initial password change before the load test');
  const project = request('POST', `/assignments/${assignment}/project`, {});
  const workspace = request('GET', `/projects/${project.id}/workspace`);
  const file = workspace.nodes.find((n) => n.kind === 'file' && n.name.endsWith('.java'));
  if (!file) fail('Assignment needs a Java template');
  const nonce = `${Date.now()}-${__VU}`;
  const saved = request('PATCH', `/projects/${project.id}/workspace`, {
    expected_revision: workspace.project.revision,
    mutation_id: `load-save-${nonce}`,
    operations: [{ op: 'update', id: file.id, content: file.content + `\n// load-verification ${nonce}\n` }],
  });
  const reread = request('GET', `/projects/${project.id}/workspace`);
  const persisted = reread.nodes.find((n) => n.id === file.id)?.content.includes(nonce);
  verify(persisted, 'own saved content survived');
  let run;
  if (!saveOnly) run = request('POST', `/projects/${project.id}/runs`, {
    expected_revision: saved.project.revision, stdin: '', idempotency_key: `load-run-${nonce}`,
  });
  const submitBody = { expected_revision: saved.project.revision, idempotency_key: `load-submit-${nonce}` };
  const submission = request('POST', `/projects/${project.id}/submissions`, submitBody);
  const repeated = request('POST', `/projects/${project.id}/submissions`, submitBody);
  verify(repeated.id === submission.id, 'submission retry is idempotent');
  verify(submission.revision === saved.project.revision, 'submission belongs to saved revision');
  if (!run) return;
  verify(!!submission.run, 'load assignment includes automatic grading tests');
  const pending = [run, submission.run];
  const observationStarted = Date.now();
  while (pending.length && Date.now() - observationStarted < 420000) {
    for (let index = pending.length - 1; index >= 0; index--) {
      const current = request('GET', `/runs/${pending[index].id}`);
      if (!['finished', 'platform_error'].includes(current.status)) continue;
      recordTimes(current);
      verify(current.status === 'finished', `${current.mode} completed without a platform error`);
      verify(current.revision === saved.project.revision, `${current.mode} used the saved revision`);
      const result = current.result_json || {};
      if (current.mode === 'manual') {
        verify(result.verdict === 'success', 'manual Java execution succeeded');
        if (expectedOutput !== undefined) verify(result.stdout === expectedOutput, 'manual stdout matches expected output');
      } else {
        verify(result.verdict === 'accepted' && result.total > 0 && result.passed === result.total, 'all automatic grading tests passed');
      }
      pending.splice(index, 1);
    }
    if (pending.length) sleep(1);
  }
  if (pending.length) {
    operationFailures.add(true);
    fail('Manual execution or automatic grading did not reach terminal status');
  }
}
