# Albedo Novel Service

Python microservice for Albedo novel reading, writing, and library favorites.

This repository is designed as a hexagonal service with two Python packages:

- `albedo_novels_core`: domain models, ports, and application use cases.
- `albedo_novels_lambda`: AWS Lambda and API Gateway adapters.

The auth service remains the source of identity, JWT issuance, and role management.
This service should validate JWTs statelessly and authorize behavior from token claims.


## Local Development (Docker Compose stack)

The shared local stack (MySQL + auth-api + novels-api + frontend) lives in the
[`albedo-infrastructure`](https://github.com/pulbhaba/albedo-infrastructure)
repository. From a full workspace checkout produced by `repo sync` against
`albedo-manifest`, run:

```bash
cd infrastructure
cp .env.example .env
docker compose up --build
```

The novels-api service is built from `../backend/novels` using the
`Dockerfile` in this repository. The container installs the `local` extra
(FastAPI + Uvicorn) and runs `python -m albedo_novels_local`, which exposes
the FastAPI app on port `8000`.

The novels container reads the following environment variables (defaults are
suitable for the local stack and are pre-populated in
`albedo-infrastructure/.env.example`):

- `HOST` / `PORT` — bind address for the local HTTP server (Compose sets
  `PORT=8000`).
- `AUTH_ISSUER` — issuer claim expected on incoming access tokens. Defaults
  to `http://localhost:8080`, matching the public issuer in access tokens
  issued by the in-stack auth service.
- `AUTH_AUDIENCE` — audience claim expected on incoming access tokens.
  Defaults to `albedo-client`, matching the client ID carried in local web
  tokens.
- `AUTH_JWKS_URL` — JWKS endpoint used to verify token signatures. Defaults
  to `http://auth-api:8080/oauth2/jwks`, the in-stack auth-api endpoint.
- `NOVELS_DB_URL` — SQLAlchemy connection URL for persistent novel, library,
  and chapter metadata. Compose sets this to the `novels` schema on the shared
  MySQL server. When it is unset, the local runner uses the in-memory
  composition instead.
- `NOVELS_CHAPTER_CONTENT_DIR` — directory for local chapter version files.
  Compose sets this to `/var/lib/albedo/novels/chapter-content` and mounts a
  named Docker volume there.
- `CORS_ALLOWED_ORIGINS` — comma-separated browser origins allowed by the local
  adapter and Lambda responses. Defaults to no allowed origins.

Override these in `infrastructure/.env` to point the novels service at an
external auth or database deployment.

Once the stack is up, the local health endpoint mirrors the Lambda adapter:

```bash
curl http://localhost:8000/health
# {"status":"ok","service":"albedo-novel-service"}
```

The `tests/test_local_app.py` and `tests/test_health_handler.py` suites
assert that the local server returns the same `/health` payload shape as the
Lambda handler.

## Lambda Entrypoint

Use this handler when wiring API Gateway to Lambda:

```text
albedo_novels_lambda.handler.lambda_handler
```

## CloudWatch logging and monitoring

The Lambda adapter emits one JSON log record when a request starts and one when
it completes. Records include the event name, method, path, status code,
duration, and (when supplied by the runtime) the Lambda request ID. Unexpected
exceptions produce a traceback record and a `request.failed` record before
being re-raised so the Lambda invocation still reports a failure.

The deployment role must include the standard `AWSLambdaBasicExecutionRole`
permissions (`logs:CreateLogGroup`, `logs:CreateLogStream`, and
`logs:PutLogEvents`). Configure a CloudWatch log group with an appropriate
retention period and add alarms or metric filters for `request.failed`, `ERROR`
records, and elevated 4xx/5xx rates in the service's infrastructure definition.

## Lambda Packaging

Build the deployable Lambda ZIP from the repository root:

```bash
./scripts/build_lambda.sh
```

The artifact is written to `dist/albedo-novels-lambda.zip`. It contains the
Lambda handler, the core and infrastructure packages, and the runtime
dependencies declared in `pyproject.toml`. Local-only FastAPI and Uvicorn
dependencies are not installed into the Lambda artifact. Set `PYTHON_BIN` to
choose the interpreter used for staging, for example
`PYTHON_BIN=.venv/bin/python ./scripts/build_lambda.sh`.

## Release artifacts

Published releases use semver tags `vMAJOR.MINOR.PATCH` that match the
`[project].version` value in `pyproject.toml`. Pushing a matching tag runs the
test suite, builds the Lambda package and an installable server wheel, and
publishes these GitHub Release assets:

- `albedo_novel_service-<version>-py3-none-any.whl` plus `.sha256` — the
  production FastAPI server package. Installing it with the `[local]` extra
  provides the HTTP server used by the shared Compose stack.
- `albedo-novels-lambda-<tag>.zip` plus `.sha256` — the AWS Lambda package.

Verify a downloaded asset from the release directory with:

```bash
sha256sum -c albedo_novel_service-0.1.0-py3-none-any.whl.sha256
```

The home-server production Compose stack pins a release tag and installs the
published wheel inside the novels container image.

## Local Development

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

### Running locally as a server

Install the local HTTP adapter and start it with Uvicorn:

```bash
pip install -e ".[local]"
uvicorn albedo_novels_local.app:app --reload --port 8000
```

The public `GET /health` endpoint returns the service health payload. When
`NOVELS_DB_URL` is unset, the authenticated `GET /novels` endpoint serves the
deterministic seeded in-memory data. When it is set, the same endpoint reads
the configured SQL database with `limit` and `offset` pagination. In both
modes, the catalog contains only published novels with at least one published
chapter and orders those books by library-favorite count, highest first, with
the novel ID as a deterministic tie-breaker. Draft books and published books
without a published chapter are omitted.

The authenticated `GET /novels/{novelId}` endpoint returns a published novel
only when it has a published chapter. Hidden and missing novels both return
`404`, so direct IDs do not reveal unpublished work, including from an owner or
editor. Manuscript work uses the protected routes below.

### Authorization

Every route except `GET /health` requires a bearer token. Roles are
independent permissions: no role implies another, so a person who both reads
and writes needs both `ROLE_USER` and `ROLE_EDITOR`.

| Role | Routes | Rights |
| --- | --- | --- |
| `ROLE_USER` | `/novels/**`, `/library/**` | Read the catalog, published novels and chapters; manage their own library |
| `ROLE_EDITOR` | `/manuscripts/**` | Create novels and manage the novels and chapters they authored, including drafts |
| `ROLE_ADMIN` | none yet | Administration only; grants no reader or writer rights |

A token without the route's role receives `403 forbidden`, even when the caller
authored the novel. Every `/manuscripts/{novelId}/**` operation also requires
the caller to be the novel's author: another author's novel returns
`404 not_found`, exactly like a missing one, so manuscript IDs do not reveal
other writers' work.

Errors use the body `{"error": "<code>", "message": "<text>"}`. Unknown paths
return `404 not_found`; a known path with an unsupported method returns
`405 method_not_allowed` with an `Allow` header. `OPTIONS` requests that are not
answered as an allowed CORS preflight return `204` without authentication.
`204 No Content` responses have an empty body. Both the FastAPI and Lambda adapters return the same statuses
and bodies.

### Manuscript operations

All `/manuscripts` routes require `ROLE_EDITOR`; other signed-in users receive
`403`. `GET /manuscripts` returns `limit`/`offset` metadata and only novels
authored by the signed-in user. It includes drafts and books with published
chapters.

The remaining manuscript routes act only on the caller's own novels; any other
novel ID returns `404`:

- `POST /manuscripts` validates a title and optional ISBN, creates a draft
  owned by the signed-in editor, and returns `201`. The ISBN may be absent,
  `null`, or blank (stored as `null`); any number of novels may have no ISBN.
  ISBNs are stored without hyphens or spaces and with an upper-case `X`
  check digit, so `0-306-40615-x` and `030640615X` are the same ISBN.
  An ISBN already used by another novel returns `409 conflict`.
- `GET /manuscripts/{novelId}` returns manuscript metadata without requiring it
  to be publicly visible.
- `PATCH /manuscripts/{novelId}` updates the title and/or ISBN of an owned
  draft. Published novels and ISBNs used by another novel return `409`, and
  invalid or empty updates return `400`.
- `GET` and `POST /manuscripts/{novelId}/chapters` list and create chapter
  metadata. New chapters are drafts in display order and all manuscript
  chapters are returned, including unpublished ones.
- `GET`, `PUT`, and `GET .../versions` under
  `/manuscripts/{novelId}/chapters/{chapterId}` read and version saved chapter
  content.
- `POST /manuscripts/{novelId}/chapters/{chapterId}/publish` publishes that
  chapter for its author.

There is no whole-novel publish route. The public `/novels` API is read-only.

### Publishing workflow

Publication is immediate and happens per chapter. Editors create a manuscript and its draft chapters, save chapter content, then publish
the chapter from its chapter record. Publishing requires content to exist and
returns `409` for an empty or already-published chapter. A chapter is a
one-way `draft` → `published` transition; callers without `ROLE_EDITOR`
receive `403` and other authors receive `404`.

The first published chapter also changes its novel to `published`, which makes
the book eligible for the common catalog. Later chapters publish independently.
The API does not expose submission, review, approval, rejection, or scheduled
publication states. Frontend clients place the publish action on the draft
chapter card, refresh the chapter and parent book after success, and present
`403` and `409` as authorization and stale-state errors respectively.

The library routes require `ROLE_USER`. `PUT /library/{novelId}/favorite` adds a visible
published book to the current user's library. Repeating the request is idempotent and
returns the existing favorite with its original timestamp. The in-memory composition keeps favorites in
memory; the MySQL composition uses the `library_entries` table. The authenticated
`GET /library` endpoint returns the current user's readable favorites as
`{"items":[{"novel": <novel representation>, "favoritedAt": <timestamp>}]}`.
Stale entries for deleted or no-longer-visible novels are omitted.
The authenticated `DELETE /library/{novelId}/favorite` endpoint removes the
favorite for the current user and returns `204 No Content`; repeating the
request is safe and returns the same response.

### Chapter metadata and content

Chapter navigation metadata is stored separately from chapter bodies. The
authenticated public `GET /novels/{novelId}/chapters` endpoint returns
`{"items":[{"novelId":"...","chapterId":"...","title":"...","displayOrder":1,"status":"draft"}]}`
in ascending display order. It returns only published chapters when the parent
book is visible; readers never receive a draft chapter or a book that contains
only drafts.

The `POST /manuscripts/{novelId}/chapters` endpoint (author with `ROLE_EDITOR`)
accepts `{"title":"..."}` and returns the created draft chapter with `201`;
chapter IDs are stable and can be passed to the manuscript content routes.
Titles must be non-empty strings of at most 255 characters. Hidden public
books and chapters return `404`; manuscript operations return `403` without
`ROLE_EDITOR` and `404` for another author's novel, and invalid titles return
`400`.

Chapter bodies are kept behind a separate content storage port so they do not
become part of the chapter metadata model. Tests and direct local runs without
`NOVELS_CHAPTER_CONTENT_DIR` use in-memory storage. The Compose local runner uses
versioned JSON files under the configured directory, backed by the
`novels-chapter-content` named volume. The Lambda composition stores immutable
versions in S3. These adapters support the same authenticated routes:

- `GET /novels/{novelId}/chapters/{chapterId}` returns the latest version,
  including its `body`, only for a published chapter of a public book.
- `GET /novels/{novelId}/chapters/{chapterId}/versions` returns version
  metadata, newest first.
- `GET /manuscripts/{novelId}/chapters/{chapterId}` returns the latest
  manuscript version for the novel's author.
- `PUT /manuscripts/{novelId}/chapters/{chapterId}` with `{"body": "..."}`
  creates the next immutable version and returns it.
- `GET /manuscripts/{novelId}/chapters/{chapterId}/versions` returns manuscript
  version metadata, newest first.

Published chapter content is readable by any `ROLE_USER` reader when its book
is visible; draft content is readable only by its author through the
manuscript path. Readers receive `404` for draft chapters and chapters of
hidden books. S3 uses keys shaped like
`novels/{novelId}/chapters/{chapterId}/versions/{version}.json`. Each object
stores the body and author/timestamp metadata; the API response is unchanged.
The Lambda role needs `s3:PutObject` and `s3:GetObject` on
`arn:aws:s3:::BUCKET/novels/*`, plus `s3:ListBucket` on the bucket, restricted
to the `novels/*` prefix. No delete permission is required. If the bucket uses
a customer-managed KMS key, grant the Lambda role `kms:GenerateDataKey` for
writes and `kms:Decrypt` for reads, scoped to that key.

## SQLAlchemy persistence

Novel persistence stores lightweight metadata only. The `novels` table contains
the title, author ID, publication status, ISBN, timestamps, and last modifier;
the `chapters` table contains chapter IDs, titles, display order, and
publication status. An existing database gets the status column with a `draft`
default, keeping old chapters private until publication. Chapter
bodies, covers, introductions, and full text belong in resource/content
storage. The schema is in
`src/albedo_novels_infrastructure/persistence/schema.sql`.
The baseline ER model and its auth-owned `users` boundary are documented in
[issue #35](https://github.com/pulbhaba/albedo-novels/issues/35); the SQLAlchemy
models in the same persistence package implement the `novels`,
`library_entries`, and `chapters` tables.

The Lambda runner uses `build_mysql_http_strategies()` to wire the novel,
library, and chapter metadata routes to SQLAlchemy repositories using
`NOVELS_DB_URL` (default:
`mysql+mysqlconnector://root:test_pass@localhost:3306/novels`). The local
runner uses the same MySQL-backed composition when `NOVELS_DB_URL` is set and
keeps the seeded in-memory metadata composition when it is unset. In the
Compose stack, `novels-api` targets the separate `novels` schema on the shared
MySQL server and creates the schema and tables at startup if necessary. Novel
metadata and favorites persist in the `mysql-data` volume; chapter bodies
persist separately in the `novels-chapter-content` volume. `docker compose
down --volumes` removes both local volumes. Direct local runs without
`NOVELS_CHAPTER_CONTENT_DIR` keep chapter bodies in memory.
Lambda requires
`NOVELS_CHAPTER_CONTENT_BUCKET` to name an existing S3 bucket; the production
composition fails during initialization if the setting is missing or invalid.
Provision the bucket in deployment infrastructure, enable encryption and
public access blocking, and configure the Lambda execution role with the
permissions above. The local filesystem adapter does not require AWS
credentials or this bucket setting.

For the shared MySQL, auth-api, novels-api, and frontend stack, run Compose
from the [`albedo-infrastructure`](https://github.com/pulbhaba/albedo-infrastructure)
repository. The local server uses `AUTH_ISSUER`, `AUTH_AUDIENCE`, and
`AUTH_JWKS_URL`; when auth-api runs in Compose, the JWKS URL is
`http://auth-api:8080/oauth2/jwks`.

## Authentication configuration

The Lambda adapter validates bearer tokens against the auth service's JWKS. Set
these values in the Lambda environment (or in the shell running it):

```text
AUTH_ISSUER=https://auth.example.com
AUTH_AUDIENCE=albedo-novel-service
AUTH_JWKS_URL=https://auth.example.com/.well-known/jwks.json
```

Tokens must contain `sub` and `roles` claims. The adapter accepts a roles array
or a whitespace/comma-separated roles string and exposes the normalized roles to
the framework-free core layer.

## Current Status

The local HTTP adapter and JWT authentication foundation are implemented. Novel persistence and
the remaining use cases are tracked in [`plan.md`](plan.md).
