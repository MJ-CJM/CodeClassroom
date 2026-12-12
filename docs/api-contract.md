# Implementation contract

First-version implementation contract; `v1-design.md` records the product scope. All endpoints use `/api`, same-origin cookies, JSON, string UUID identifiers, ISO UTC timestamps. Lists return plain arrays (limit/offset supported). Errors use `{detail: string | object}`. The browser never calls an execution service directly.

## Identity / classroom / assignments

- `POST /auth/login {username,password}` → User; `/auth/me` → User; `/auth/logout` → 204; `/auth/password {current_password,new_password}` → 204 (revokes all sessions; log in again).
- Login keeps the `username` request field for compatibility. Trim its surrounding whitespace, resolve the case-insensitive original `User.username` first, and only when absent resolve a unique student `User.name` as an English alias. Alias syntax is `[A-Za-z][A-Za-z0-9_.-]{1,79}`; compare trimmed names case-insensitively across all students, including inactive students. Duplicate aliases are rejected, teachers do not receive display-name aliases, and an existing username never falls back after a disabled-account or password failure. Return the original User ID/username and enforce the existing forced-password-change/session/object permissions. The account row lock serializes password reset and login; both identifiers share the account's failed-login budget as well as the existing identifier/IP limits. All credential/alias failures share one generic 401 response. This requires no migration or changes to existing usernames, password hashes or project ownership. Changing the display name changes its alias; the original username remains valid.
- User: `{id,username,name,role,must_change_password}`. `role=teacher|student`. `PATCH /auth/me {name}`.
- `GET/POST /classes`, create `{name}`; class `{id,name,teacher_id,archived_at}`. `PATCH /classes/:id {name?,archived?}`.
- `GET /classes/:id/students` → User[]; `POST {mode:"create"|"existing",username,name?,password?}` creates a student with a one-time password or joins an existing exact username; response User. Create mode requires name/password and returns 409 if the account exists without joining or changing credentials. Existing mode accepts username only and returns 404 for an unknown account. Omitted mode is inferred from the presence of name/password for older API clients. `DELETE /classes/:id/students/:student_id` → 204.
- `POST /classes/:id/students/:student_id/reset-password` (no body) → `{username,temporary_password,must_change_password:true}`. Only the class owner may reset an active student currently enrolled in an unarchived class. The generated password is returned once with `Cache-Control: no-store`; only its hash is stored. All student sessions are revoked and the next login requires a password change.
- `GET /classes/:id/assignments`, `GET /assignments` (accessible published assignments for students, own for teachers), `POST /classes/:id/assignments`, `GET/PATCH /assignments/:id`, `POST /assignments/:id/publish`.
- Assignment: `{id,class_id,title,description,template_json,tests_json,deadline,allow_late,published_at,archived_at,deleted_at,updated_at,revision,template_version,toolchain}`. Template: `{source_root:'src',main_class:'Main',nodes:[{path:'src',kind:'directory'},{path:'src/Main.java',kind:'file',content:'...'}]}`. Tests: `[{id:string,name,stdin,expected_output,hidden:boolean}]`; student serialization omits hidden cases completely. No private fields in student payload.

### Assignment management V2.1 and V2.2

- Teacher lists include claimed, submitted and pending counts across all student copies, including past enrollments. Only the newest submission per project contributes to pending reviews. Teacher demonstrations are excluded.
- Send `expected_revision` in PATCH JSON, including archive changes. Send it in the query for POST publish (defaults to revision 1 for newly created drafts), POST withdraw, DELETE assignment and POST restore. A 409 requires reloading and reconciling local changes. Only unclaimed published work can return to drafts. Restoring published work leaves it archived until explicitly reopened.
- POST `/assignments/:id/corrections` takes `{expected_revision, note, template_json}`. Existing copies retain their original content. Students with older copies receive the original template and correction notes on detail reads. GET `/assignments/:id/template.zip?version=N` downloads only the current template. Historical copies remain read-only for enrolled students after removal.
- POST `/classes/:id/template-trials` takes `{template_json, stdin, idempotency_key}` and returns a teacher-only manual run. Poll GET `/runs/:id`. GET `/teacher/my-sources` lists the teacher's saved projects. GET `/teacher/my-sources/:id` returns a snapshot of one such project. Neither operation creates a student copy.
- To copy, create an unpublished assignment in the selected class with the reviewed fields, template and tests. Do not send the old deadline or project identifiers. Java remains fixed at 17.

## Projects / workspace (project agent)

- `GET /classes/:id/projects?student_id=&kind=all|personal|assignment&q=&limit=100&offset=0` → Project[] with `student:User`, `assignment_title:string|null`, `read_only:true`. Teacher only; active class members' personal practices and this class's assignment drafts, newest saved first. Deleted projects and other classes' assignments are excluded. Optional search matches project name, student name and username; `%` is literal.
- `GET/POST /projects` create `{name}` personal practice. Project: `{id,owner_id,assignment_id,name,source_root,main_class,revision,started_at,updated_at,help_requested_at,help_resolved_at,read_only?}`. `PATCH /projects/:id {name}`, `DELETE` soft deletes practice only.
- `POST /assignments/:id/project` → current student's project, create from template if absent.
- `GET /projects/:id/workspace` → `{project,nodes,read_only}`. Node `{id,project_id,parent_id,name,kind,content}`. IDs may be created by client via crypto.randomUUID.
- `PATCH /projects/:id/workspace {expected_revision,operations:[...]}` → full workspace. Ops: `{op:'create',id,parent_id,name,kind,content?}`, `{op:'update',id,content}`, `{op:'move',id,parent_id,name}`, `{op:'delete',id}`, `{op:'configure',source_root,main_class}`. atomic, locks project; conflict HTTP 409. Allows `mutation_id` for response-loss recovery if implemented.
- Snapshot from `app.services.workspace.make_snapshot(db,project)` → `{schema_version:1,revision,source_root,main_class,toolchain:'java17',nodes:[{path,kind,content?}]}`. `validate_template(template)` validates same path tree, raises HTTPException 422. `initialize_nodes(db,project,template)` imports a validated template; root can call these dynamically once agent implements.
- `PUT /projects/:id/help {action:'request'|'cancel'|'resolve'}` → Project. Practice cannot request help.

## Runs/submissions (execution agent)

- `POST /projects/:id/runs {expected_revision,stdin, idempotency_key}` → Run (202).
- `GET /runs/:id`, `GET /projects/:id/runs` → Run / RunSummary[]. Run `{id,project_id,submission_id,mode,status,revision,created_at,started_at,finished_at,result_json}`. `mode=manual|judge`; status `queued|dispatching|running|finished|platform_error`. `started_at` is null until first worker claim, preserved across lease recovery; it measures business queue wait, not remote CPU start. Result shape `{verdict,stdout?,stderr?,compile_output?,message?,passed?,total?,cases?:[{name,hidden,verdict,stdin?,expected_output?,stdout?,stderr?,compile_output?}]}`. Student hidden cases contain only a generic name, `hidden:true`, and `verdict:accepted|failed`; no hidden raw outputs, detailed failure verdicts, tokens, internal quarantine metadata, or config/test secrets. `/api/health` includes `runner_enabled` (configuration gate, not live certification).
- RunSummary has the same Run metadata, with `result_json:null|{verdict,passed?,total?}`; it excludes cases, logs, message, stdin and snapshots. Summary SQL projections do not load source or output blobs.
- `POST /projects/:id/submissions {expected_revision,idempotency_key}` → Submission (201). Durable despite runner disabled/unavailable; no tests → no judge run. `expected_revision` is a strict nonnegative integer (booleans rejected).
- Submission detail `{id,project_id,number,revision,snapshot_json,submitted_at,is_late,score,feedback,reviewed_at,run:Run|null}`. `GET /submissions/:id`, POST submission and PATCH review return this full detail. Source snapshots are immutable; only a teacher can change score/feedback.
- `GET /projects/:id/submissions` → SubmissionSummary[] with pagination. SubmissionSummary includes the same metadata and `revision`, excludes `snapshot_json`, and has `run:RunSummary|null`. Fetch GET detail to open historical source.
- `PATCH /submissions/:id/review {score:integer,feedback:string}` → Submission. Score is a strict integer in 0–100 (booleans rejected).
- `GET /assignments/:id/progress` → `[{student:User,member_active:boolean,project:Project|null,latest_run:RunSummary|null,latest_submission:SubmissionSummary|null,consecutive_failures:number}]` (teacher only). Includes historical members who have been removed; those students still cannot access the class or its projects. Consecutive failures counts finished manual executions in that project until the most recent success; judging runs and platform errors do not increment it. Progress contains no source snapshots or large output logs.
- A 120-second queue timeout and a 300-second deadline after first claim are independent. Business `platform_error` does not imply the remote sandbox stopped: uncertain executions retain an internal global/student slot reservation until remote termination or explicit operator confirmation. No automatic retry of an unknown POST, and no internal token/quarantine fields are public API output.

## Python implementation

SQLAlchemy sync sessions. `get_db` yields Session and rolls back on error; routes commit explicitly. `utcnow()` aware UTC from models. IDs strings, Python-generated UUIDs.

Models: User, SessionToken, Classroom, ClassMember, Assignment, Project, Node, Submission, Run. Attributes use contract names; Project adds `deleted_at`, `last_mutation_id`, `last_mutation_hash`; Submission adds `request_hash`; Run adds `request_hash, tokens_json, lease_until, attempt, started_at, dispatched_at, result_json, snapshot_json,test_config_json,stdin`.

Dependencies: `from app.db import get_db, SessionLocal`; `from app.auth import current_user, authenticated_user, require_teacher, get_classroom, get_assignment, get_project`; helper signatures `(db, user, resource_id, *, write=False, lock=False)`; `get_classroom` uses `write` for teacher requirement; project writes only owner student. `current_user` rejects forced password change, `authenticated_user` allows it. Each route may declare own Pydantic body models. Routers export `router` and have no `/api` prefix; main adds prefix. `serialize_project` lives in project route, execution agent can import it; `serialize_user` in auth.

Execution disabled by default: actual student code must never execute in app container/host. Settings expose `runner_mode` (`disabled|judge0|sandbox`), `sandbox_url`, `sandbox_token`, `judge0_url`, `judge0_token`, `judge0_language_id` (89 for controlled multifile), `runner_verified`, `runner_image_digest`, limits. The local sandbox overlay adds an authenticated trusted Docker gateway; student containers are non-root, network-disabled, resource-limited, ephemeral and receive no socket or business volume. Public deployments require a separately isolated execution host. Deployment probes and explicit verification gate execution; no privileged student containers are used. Tests may inject an in-process fake HTTP transport without exposing a simulation feature to users.

账号初始密码及修改／重置密码统一要求 8–128 个字符；登录继续校验已有密码，不改变密码哈希或会话策略。

All write request models recursively reject NUL and invalid UTF-8 before PostgreSQL/JSONB persistence. Worker output is normalized for valid UTF-8, NUL is replaced with U+FFFD, and frozen byte limits are enforced before persistence.

Teacher personal-practice access: an active membership in any class taught by the current teacher grants read-only access to that student’s personal project, workspace and run history/detail. Writes, rename, delete and execution remain owner-only. Other classes’ assignment projects remain protected by their own teacher authorization. Removing the last active teaching membership revokes personal-work access on every API read.

## 课堂资料扩展

按班级发布 Tips、笔记和多文件案例，草稿与发布、未读与打开记录、下载和独立练习副本接口见 [课堂资料接口与权限](classroom-materials.md#接口)。新增写接口沿用登录、Origin 和对象权限校验；更新必须携带修订号。
