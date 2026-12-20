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
- `AUTH_AUDIENCES` — comma-separated list of allowed audiences for incoming
  access tokens. The auth service sets `aud` to the requesting client ID, so
  set it to `albedo-client,albedo-mobile` to accept both web and mobile
  tokens. A token is accepted when its `aud` claim (a string or an array)
  contains at least one listed value. Takes precedence over `AUTH_AUDIENCE`
  whenever it is set to a non-blank value.
- `AUTH_AUDIENCE` — legacy single allowed audience, used only when
  `AUTH_AUDIENCES` is unset or blank. The local stack currently sets it to
  `albedo-client`, which accepts web tokens only. Startup fails when neither
  variable yields at least one audience.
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
- `LOG_LEVEL` — level for the service's application loggers (the
  `albedo_novels` hierarchy, for example `albedo_novels.migrations`): `DEBUG`,
  `INFO`, `WARNING`, `ERROR`, or `CRITICAL`, case-insensitive. Defaults to
  `INFO`; an unknown value also means `INFO`. The local server writes these
  records to standard error next to Uvicorn's own lines (for example
  `INFO:     albedo_novels.migrations - applying schema migration 0001: ...`),
  so they appear in `docker logs`. Uvicorn's access and server logs are not
  affected. The Lambda adapter honours the same variable for its JSON records.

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
dependencies are not installed into the Lambda artifact. Pillow (cover image
decoding) ships native code like `cryptography` does, so build the artifact on
Linux for the Lambda architecture (CI builds on x86-64 Ubuntu; the manylinux
wheels it installs run on the Lambda Python 3.12 runtime). Set `PYTHON_BIN` to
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
`NOVELS_DB_URL` is unset, the authenticated endpoints serve deterministic
seeded in-memory data; when it is set, they use the configured SQL database.
Both modes implement the same contract below.

### Novel representation

Every novel response uses these fields. Reader views (`/novels`,
`/novels/{novelId}`, `/library`) contain the first table; manuscript views
(every `/manuscripts` novel response) add the second.

| Field | Type | Notes |
| --- | --- | --- |
| `id` | string | Novel ID |
| `title` | string | 1–255 characters |
| `authorId` | string | Author's token subject |
| `authorName` | string | Pen name from the token `name` claim, else the subject. It changes on every manuscript write by the author (novel create, update, and delete; chapter create, save, rename, publish, unpublish, reorder, and delete; cover upload and removal): when the token carries a usable `name` that differs from the stored name, every novel of that author is renamed at once, without changing `updatedAt`. Reads and reader or administrator requests never change it. The claim is trimmed and whitespace-collapsed; it is ignored (the subject is used) when longer than 50 characters or when it contains control or format characters such as bidi overrides or zero-width spaces (a zero-width joiner between visible characters is allowed) |
| `isbn` | string or `null` | Stored without hyphens or spaces, upper-case `X` |
| `status` | `"draft"` or `"published"` | Publication status; changes only by publishing a chapter |
| `createdAt`, `updatedAt` | ISO-8601 string | `updatedAt` also moves whenever a chapter is published |
| `synopsis` | string | Plain text, at most 5000 characters; `""` when unset |
| `coverUrl` | string or `null` | External cover the author pasted: absolute `http`/`https` URL, at most 500 characters, without a user name or password and without whitespace, control, or format characters |
| `coverImageUrl` | string or `null` | Uploaded cover (see [Cover images](#cover-images)): `/covers/{novelId}/{sha256}.{jpg\|png\|webp}`, a path relative to the service root, or `null` when none was uploaded. Display `coverImageUrl ?? coverUrl`: an upload wins |
| `genres` | string[] | 0–3 genre slugs from `GET /genres`, in the author's order |
| `tags` | string[] | 0–10 free-text tags, 1–30 characters, trimmed, lower-cased, de-duplicated |
| `completionStatus` | `"ongoing"`, `"completed"`, or `"hiatus"` | Default `"ongoing"` |
| `publishedChapterCount` | integer | Published chapters |
| `latestChapterPublishedAt` | ISO-8601 string or `null` | Most recent chapter publication |
| `favoriteCount` | integer | Readers who added the novel to their library |

| Manuscript-only field | Type | Notes |
| --- | --- | --- |
| `chapterCount` | integer | All chapters |
| `draftChapterCount` | integer | Unpublished chapters |
| `moderation` | object or `null` | `null` unless an administrator took the novel down; then `{"state": "taken_down", "reason": string, "at": ISO-8601 string}` (see [Administration](#administration)) |

Counts are computed with aggregate SQL queries, not per novel.

### Catalog

`GET /novels` (`ROLE_USER`) returns `{"items": [<novel>], "total", "limit",
"offset"}` for published novels with at least one published chapter. Draft
books, published books without a published chapter, and books taken down by
an administrator are never listed.

| Parameter | Values | Default |
| --- | --- | --- |
| `q` | Case-insensitive substring of the title, author name, or any tag; at most 100 characters; blank is ignored | none |
| `genre` | A genre slug; retired genres are accepted (their novels keep them) | none |
| `status` | `ongoing`, `completed`, or `hiatus` (the completion status) | none |
| `sort` | `updated` (latest chapter publication, newest first), `popular` (favorite count, highest first), `new` (first chapter publication, then creation, newest first), `title` (case-insensitive A–Z) | `updated` |
| `limit` | Integer 1–100 | 20 |
| `offset` | Integer 0–100000 | 0 |

Ties are broken deterministically: `popular` by latest chapter publication and
then ID, the other orders by novel ID. Any invalid parameter, including an
unknown genre, returns `400` with
`{"error": "validation_error", "message": "...", "field": "<parameter>"}`.

`GET /novels/{novelId}` (`ROLE_USER`) returns one novel under the same
visibility rule. Hidden and missing novels both return `404`, so direct IDs do
not reveal unpublished work, including to an owner or editor. This response
alone adds two fields for the caller: `inLibrary` (boolean, whether the caller
favorited the novel) and `progress` (the caller's
[reading progress](#reading-progress) or `null`).

`GET /genres` returns the assignable genres for any signed-in user, whatever
their roles: `{"items": [{"slug": "fantasy", "name": "Fantasy"}, ...]}`, in
display order. Retired genres are left out. The list starts as fantasy,
sci-fi, romance, mystery, thriller, horror, adventure, action, comedy, drama,
slice-of-life, historical, litrpg, cultivation, school-life, isekai, poetry,
and non-fiction; administrators add, rename, and retire genres (see
[Administration](#administration)).

### Authorization

Every route except `GET /health` and the public cover route
`GET /covers/{novelId}/{file}` (see [Cover images](#cover-images)) requires a
bearer token. Roles are
independent permissions: no role implies another, so a person who both reads
and writes needs both `ROLE_USER` and `ROLE_EDITOR`.

| Role | Routes | Rights |
| --- | --- | --- |
| `ROLE_USER` | `/novels/**`, `/library/**` | Read the catalog, published novels and chapters; manage their own library and reading progress |
| `ROLE_EDITOR` | `/manuscripts/**` | Create novels and manage the novels and chapters they authored, including drafts |
| `ROLE_ADMIN` | `/moderation/**` | Take published novels down and restore them, read their published chapters, and manage genres; grants no reader or writer rights and never shows drafts |

A token without the route's role receives `403 forbidden`, even when the caller
authored the novel. Every `/manuscripts/{novelId}/**` operation also requires
the caller to be the novel's author: another author's novel returns
`404 not_found`, exactly like a missing one, so manuscript IDs do not reveal
other writers' work.

Errors use the body `{"error": "<code>", "message": "<text>"}`; validation
errors (`400 validation_error`) also name the offending input in `field`
(`title`, `isbn`, `synopsis`, `coverUrl`, `genres`, `tags`, `completionStatus`,
`status`, or `body` for a manuscript; the query parameter for the catalog;
`chapterId`, `position`, or `body` for reading progress).
Unknown paths
return `404 not_found`; a known path with an unsupported method returns
`405 method_not_allowed` with an `Allow` header. `OPTIONS` requests that are not
answered as an allowed CORS preflight return `204` without authentication.
`204 No Content` responses have an empty body. Both the FastAPI and Lambda adapters return the same statuses
and bodies.

### Manuscript operations

All `/manuscripts` routes require `ROLE_EDITOR`; other signed-in users receive
`403`. `GET /manuscripts` returns `limit`/`offset` metadata (out-of-range values are clamped to 1–100 and 0–100000) and only novels
authored by the signed-in user. It includes drafts and books with published
chapters.

The remaining manuscript routes act only on the caller's own novels; any other
novel ID returns `404`:

- `POST /manuscripts` creates a draft owned by the signed-in editor and
  returns `201` with the manuscript view. The body requires `title` and accepts
  `isbn`, `synopsis`, `coverUrl`, `genres`, `tags`, and `completionStatus`
  (rules in the table above; omitted fields take their defaults). Genres must
  be listed by `GET /genres`; a retired genre returns `400` with `field`
  `genres`. The ISBN may
  be absent, `null`, or blank (stored as `null`); any number of novels may have
  no ISBN. ISBNs are stored without hyphens or spaces and with an upper-case
  `X` check digit, so `0-306-40615-x` and `030640615X` are the same ISBN.
  An ISBN already used by another novel returns `409 conflict`.
- `GET /manuscripts/{novelId}` returns the manuscript view without requiring
  the novel to be publicly visible.
- `PATCH /manuscripts/{novelId}` updates any of `title`, `isbn`, `synopsis`,
  `coverUrl`, `genres`, `tags`, and `completionStatus`, before or after
  publication. Fields absent from the body are kept; `null` clears `isbn`,
  `coverUrl`, and `synopsis`, and `[]` or `null` clears `genres` and `tags`
  (the lists are replaced, not merged). New genres must not be retired; a
  genre the novel already has stays allowed after it is retired, so the
  current list can be sent back unchanged. `status` is not editable: a body
  containing it returns `400` with `field` `status`. A body without any
  updatable field returns `400` with `field` `body`; an ISBN used by another
  novel returns `409`. The author name is refreshed from the token.
- `DELETE /manuscripts/{novelId}` deletes the novel with its chapters, their
  content versions, its genres and tags, and every reader's favorite of it;
  `204` with no body.
- The chapter routes under `/manuscripts/{novelId}/chapters` are described in
  [Chapter lifecycle](#chapter-lifecycle).

There is no whole-novel publish route. The public `/novels` API is read-only.

### Publishing workflow

Publication happens per chapter; see [Chapter lifecycle](#chapter-lifecycle).
The first published chapter also changes its novel to `published`, which makes
the book eligible for the common catalog. A book stays visible to readers while
it has at least one published chapter; unpublishing or deleting its last
published chapter hides it again (the novel `status` stays `published`). Every
chapter publication, including publishing changes, bumps the novel's
`updatedAt`, which drives the catalog's default `updated` order. The API does
not expose submission, review, approval, rejection, or scheduled publication
states.

The library routes require `ROLE_USER`. `PUT /library/{novelId}/favorite` adds a visible
published book to the current user's library. Repeating the request is idempotent and
returns the existing favorite with its original timestamp. The in-memory composition keeps favorites in
memory; the MySQL composition uses the `library_entries` table. The authenticated
`GET /library` endpoint returns the current user's readable favorites as
`{"items":[{"novel": <novel representation>, "favoritedAt": <timestamp>,
"progress": <reading progress or null>, "latestChapter": {"chapterId",
"number", "title", "publishedAt"} or null, "unreadChapterCount": <integer>}]}`.
`latestChapter` is the last published chapter in reading order (its `number`
equals the published chapter count). `unreadChapterCount` counts the published
chapters after the progress chapter, or all published chapters when there is
no progress. Progress, latest chapters, and counts for the whole library are
loaded with a fixed number of aggregate queries.
Stale entries for deleted or no-longer-visible novels are omitted.
The authenticated `DELETE /library/{novelId}/favorite` endpoint removes the
favorite for the current user and returns `204 No Content`; repeating the
request is safe and returns the same response.

### Chapter lifecycle

A chapter has a **working draft** that only its author sees and, once
published, a **published version** that readers see. Saving never changes
what readers see; publishing does.

The chapter **title** has one source of truth: the chapter metadata. It is not
versioned. It changes through `PATCH` or through `title` in the draft `PUT`,
and readers see a new title at once. Only the body is versioned.

Bodies are stored as numbered versions. Saves coalesce so autosave does not
grow the history: while the latest version is unpublished, a save overwrites
it in place (same `version`, new `updatedAt`). A save starts a new version
only when there is no stored body yet or the latest version has been
published. Published versions are never changed. A save whose body equals the
stored draft writes no content (so re-saving a published chapter unchanged
does not create pending changes).

#### Chapter model (author view)

Returned by the manuscript chapter routes.

| Field | Type | Meaning |
| --- | --- | --- |
| `novelId`, `chapterId` | string | Stable IDs |
| `title` | string | 1–255 characters; default `"Untitled chapter"` |
| `displayOrder` | integer | Position, contiguous from 1 |
| `status` | `"draft"` or `"published"` | Whether readers can open the chapter |
| `createdAt`, `updatedAt` | ISO-8601 string | `updatedAt` moves on every draft save, rename, publish, and unpublish (not on reorder) |
| `publishedAt` | ISO-8601 string or `null` | First publication; kept after unpublishing |
| `lastPublishedAt` | ISO-8601 string or `null` | Most recent publication (including publishing changes) |
| `wordCount` | integer | Words in the working draft: each Han, Hiragana, Katakana, or Hangul character counts as one word; other scripts (Latin, Sinhala, …) count whitespace-separated words |
| `hasUnpublishedChanges` | boolean | `true` when the chapter is published and the draft differs from the published version |
| `publishedVersion` | integer or `null` | Version readers see; `null` while the chapter is a draft |
| `latestVersion` | integer | Working-draft version; `0` means no stored body (empty draft) |

The working draft (`GET`/`PUT .../chapters/{chapterId}`) is the chapter model
plus `version` (= `latestVersion`) and `body`.

#### Manuscript chapter routes

All require `ROLE_EDITOR` (`403` otherwise) and act only on the caller's own
novels; another author's novel or an unknown chapter returns `404`. Invalid
input returns `400 {"error":"validation_error","message":"...","field":"..."}`.

| Route | Request | Success |
| --- | --- | --- |
| `GET /manuscripts/{novelId}/chapters` | – | `200 {"items":[chapter model…]}` in display order, drafts included |
| `POST /manuscripts/{novelId}/chapters` | optional `{"title"?: string, "body"?: string}`; no body allowed | `201` chapter model, appended at the end; `body` may be empty |
| `PUT /manuscripts/{novelId}/chapters/order` | `{"chapterIds": [string…]}` | `200 {"items":[chapter model…]}` in the new order |
| `GET /manuscripts/{novelId}/chapters/{chapterId}` | – | `200` working draft; a new chapter has `"body":""`, `"version":0` |
| `PUT /manuscripts/{novelId}/chapters/{chapterId}` | `{"body": string, "title"?: string, "baseUpdatedAt"?: string}` | `200` working draft |
| `PATCH /manuscripts/{novelId}/chapters/{chapterId}` | `{"title": string}` | `200` chapter model |
| `DELETE /manuscripts/{novelId}/chapters/{chapterId}` | – | `204`, no body |
| `GET /manuscripts/{novelId}/chapters/{chapterId}/versions` | – | `200 {"items":[{"novelId","chapterId","version","createdAt","updatedAt","createdBy"}…]}`, newest first |
| `POST /manuscripts/{novelId}/chapters/{chapterId}/publish` | – | `200` chapter model |
| `POST /manuscripts/{novelId}/chapters/{chapterId}/unpublish` | – | `200` chapter model |

- **Create:** `title` must be a non-empty string (`field: title`); `body` must
  be a string of at most 500000 characters (`field: body`). Display orders are
  assigned safely when chapters are created concurrently.
- **Save draft (`PUT`):** `body` is required and may be `""`; send the whole
  body on every save. `title`, when present, renames the chapter. A
  non-object body, a missing or non-string `body`, or an over-long body return
  `field: body`; an empty `title` returns `field: title`. `baseUpdatedAt` is
  optional: send the `updatedAt` from the last loaded or saved draft, and a
  save that is stale (the chapter changed since, for example in another tab)
  returns `409 conflict` without saving. A non-string `baseUpdatedAt` returns
  `field: baseUpdatedAt`.
- **Publish:** publishes the working draft. The title and the body must be
  non-blank (`400` with `field: title` or `field: body`). On a published
  chapter with `hasUnpublishedChanges`, this publishes the changes ("Publish
  changes"). With nothing pending it is a no-op returning `200`. Sets
  `publishedAt` on the first publication and `lastPublishedAt` every time; the
  chapter and novel updates are written in one transaction. While the novel
  is taken down by an administrator, publishing (a draft or pending changes)
  returns `409 conflict` with a message saying so; editing, saving drafts,
  and unpublishing still work, and publishing works again once the novel is
  restored. Publishing locks the novel row before this check, and a takedown
  locks the same row, so a publish and a takedown never interleave.
- **Unpublish:** sets `status` to `draft` and `publishedVersion` to `null`;
  the content and history are kept and readers get `404`. Unpublishing a draft
  is a no-op returning `200`. Editing after unpublishing starts a new version,
  so the previously published text stays intact.
- **Reorder:** `chapterIds` must list every chapter of the novel exactly once
  (`400` with `field: chapterIds` for missing, extra, unknown, or duplicate
  IDs, or a non-list). The new order is applied atomically.
- **Delete:** removes the chapter, all its content versions, and every
  reader's progress that points at it; later chapters move up so
  `displayOrder` stays contiguous.

#### Reader routes

Require `ROLE_USER`.

Chapter **numbers** count published chapters only: the published chapters in
reading order (`displayOrder`, then chapter ID) are numbered 1, 2, 3, …, so a
draft between two published chapters takes no number and does not shift the
others. Numbers follow reorder, publish, unpublish, and delete immediately.
`displayOrder` stays the author's position among all chapters.

- `GET /novels/{novelId}/chapters` returns `{"items":[…]}` with only the
  published chapters, in reading order, when the book is visible (otherwise
  `404`). Each item:

  | Field | Type | Meaning |
  | --- | --- | --- |
  | `novelId`, `chapterId`, `title`, `displayOrder` | | As in the chapter model |
  | `status` | `"published"` | Always published here |
  | `number` | integer | 1-based position among the published chapters |
  | `publishedAt` | ISO-8601 string | First publication |
  | `lastPublishedAt` | ISO-8601 string | Most recent publication |
  | `wordCount` | integer | Words in the published body, as in the chapter content; unpublished edits are never counted |

- `GET /novels/{novelId}/chapters/{chapterId}` returns the published version
  only. Draft chapters, unpublished edits, and chapters of hidden books are
  never returned (`404`).

  | Field | Type | Meaning |
  | --- | --- | --- |
  | `novelId`, `chapterId`, `title`, `displayOrder` | | As in the chapter model |
  | `novelTitle` | string | The novel's title |
  | `number` | integer | 1-based position among the published chapters |
  | `totalPublishedChapters` | integer | Published chapters in the novel |
  | `previousChapterId`, `nextChapterId` | string or `null` | Adjacent published chapters in reading order; `null` at either end |
  | `version` | integer | Published body version |
  | `publishedAt`, `lastPublishedAt` | ISO-8601 string | First and most recent publication |
  | `wordCount` | integer | Words in the published body |
  | `body` | string | Published body |

Version history is available only to the author (the public
`/novels/{novelId}/chapters/{chapterId}/versions` route was removed).

Chapters of a novel taken down by an administrator return `404` on both
routes, like chapters of any hidden book.

#### Reading progress

Each reader has at most one reading position per novel, stored on the server
so it follows them across devices. Require `ROLE_USER` (`403` otherwise).

| Route | Request | Success |
| --- | --- | --- |
| `PUT /novels/{novelId}/progress` | `{"chapterId": string, "position"?: number or null}` | `200` reading progress |
| `GET /novels/{novelId}/progress` | – | `200` reading progress; `204` with no body when the reader has none yet |

Reading progress body:

| Field | Type | Meaning |
| --- | --- | --- |
| `novelId`, `chapterId` | string | The novel and the chapter the reader is on |
| `chapterNumber` | integer | The chapter's current number among the published chapters |
| `position` | number or `null` | Scroll fraction within the chapter, `0` to `1`; `null` when not sent |
| `updatedAt` | ISO-8601 string | Time of the last `PUT` |

- `PUT` replaces the reader's position in the novel (last write wins, moving
  back is allowed). It is the only reader request that writes; every reader
  `GET` is read-only.
- `chapterId` must be a non-empty string of at most 255 characters
  (`field: chapterId`); `position`, when present and not `null`, must be a
  number from 0 to 1 (`field: position`; booleans and strings are rejected); a
  non-object body returns `field: body`. All `400 validation_error`.
- The chapter must be a published chapter of the novel, and the novel must be
  visible; otherwise `404 not_found` (drafts, unknown chapters, another
  novel's chapter, hidden or missing novels).
- Progress that points at a chapter that is no longer published reads as no
  progress: `GET` returns `204`, and `progress` is `null` in `GET /library`
  and `GET /novels/{novelId}` (unread counts then cover every published
  chapter). The stored row is kept, so republishing the chapter restores it.
  Deleting the chapter or the novel deletes the progress.

#### Storage

Chapter metadata is stored separately from chapter bodies. Tests and direct
local runs without `NOVELS_CHAPTER_CONTENT_DIR` use in-memory storage. The
Compose local runner stores versioned JSON files under the configured
directory, backed by the `novels-chapter-content` named volume; the Lambda
composition stores them in S3 under
`novels/{novelId}/chapters/{chapterId}/versions/{version}.json`. Each version
stores the body and its author and timestamps (`createdAt`, `updatedAt`).
Saving an unpublished draft version replaces its file or object in place.
The Lambda role needs `s3:PutObject`, `s3:GetObject`, and `s3:DeleteObject`
(chapter and novel deletion) on `arn:aws:s3:::BUCKET/novels/*`, plus
`s3:ListBucket` on the bucket, restricted to the `novels/*` prefix. If the
bucket uses a customer-managed KMS key, grant the Lambda role
`kms:GenerateDataKey` for writes and `kms:Decrypt` for reads, scoped to that
key.

### Administration

All `/moderation` routes require `ROLE_ADMIN`; every other caller (readers,
editors, both) receives `403 forbidden`, checked before the request is
validated. `ROLE_ADMIN` grants nothing else in this service. Administrators
see novels that have been published at least once (novel `status`
`published`, whether taken down or not) and only their metadata and
published chapters: draft-only novels return `404`, and draft chapters,
draft bodies, and unpublished edits are never returned. Reads never write.

| Route | Request | Success |
| --- | --- | --- |
| `GET /moderation/novels` | query `q`, `state`, `limit`, `offset` | `200 {"items":[moderated novel…],"total","limit","offset"}` |
| `GET /moderation/novels/{novelId}` | – | `200` moderated novel plus `chapters` |
| `GET /moderation/novels/{novelId}/chapters/{chapterId}` | – | `200` published chapter content |
| `POST /moderation/novels/{novelId}/takedown` | `{"reason": string}` | `200` moderated novel |
| `POST /moderation/novels/{novelId}/restore` | – | `200` moderated novel |
| `GET /moderation/genres` | – | `200 {"items":[genre…]}` |
| `POST /moderation/genres` | `{"slug": string, "name": string}` | `201` genre |
| `PATCH /moderation/genres/{slug}` | `{"name"?: string, "retired"?: boolean}` | `200` genre |

**Moderated novel:** the [reader novel fields](#novel-representation) (`id`,
`title`, `authorId`, `authorName`, `isbn`, `status` (always `published`),
`createdAt`, `updatedAt`, `synopsis`, `coverUrl`, `genres`, `tags`,
`completionStatus`, `publishedChapterCount`, `latestChapterPublishedAt`,
`favoriteCount`) plus `moderation`:

| Field | Type | Meaning |
| --- | --- | --- |
| `moderation.state` | `"published"` or `"taken_down"` | Whether readers can see the novel (subject to having a published chapter) |
| `moderation.reason` | string or `null` | The takedown reason while taken down, else `null` |
| `moderation.at` | ISO-8601 string or `null` | Time of the last takedown or restore; `null` if no administrator has acted |
| `moderation.by` | string or `null` | Token subject of the administrator who acted last |

`GET /moderation/novels/{novelId}` adds `chapters`: the published chapters in
reading order, each `{"number", "chapterId", "title", "publishedAt",
"lastPublishedAt"}` (numbers as for readers). `GET
/moderation/novels/{novelId}/chapters/{chapterId}` returns the same body as
the reader chapter content (`novelId`, `novelTitle`, `chapterId`, `title`,
`displayOrder`, `number`, `totalPublishedChapters`, `previousChapterId`,
`nextChapterId`, `version`, `publishedAt`, `lastPublishedAt`, `wordCount`,
`body`), also while the novel is taken down; a draft or unknown chapter
returns `404`.

**List parameters** (invalid values return `400 validation_error` naming the
parameter):

| Parameter | Values | Default |
| --- | --- | --- |
| `q` | Case-insensitive substring of the title or author name, or an exact novel ID or author ID; at most 100 characters; blank is ignored | none |
| `state` | `published` or `taken_down` (`moderation.state`) | both |
| `limit` | Integer 1–100 | 20 |
| `offset` | Integer 0–100000 | 0 |

Items are ordered by `updatedAt`, newest first, then by ID.

**Takedown and restore.** `reason` is required, trimmed, 1–500 characters;
line breaks and tabs are allowed, other control and format characters are not
(`400` with `field: reason`; a non-object body gives `field: body`). Taking
down a novel that is already taken down replaces the reason, administrator,
and time. Restoring clears the reason and records the restoring administrator
and time; restoring a novel that is not taken down changes nothing and
returns `200`. A draft-only or unknown novel returns `404`.

While a novel is taken down:

- Readers get `404` from `GET /novels/{novelId}`, its chapter list and chapter
  content, `GET`/`PUT /novels/{novelId}/progress`, and
  `PUT /library/{novelId}/favorite`; the catalog and `GET /library` leave it
  out (and unread counts skip it). `DELETE /library/{novelId}/favorite` still
  works. Favorites, reading progress, chapters, and content are kept, so a
  restore brings everything back as it was.
- Its author still sees it in `/manuscripts` with `moderation`
  `{"state":"taken_down","reason","at"}` (without the administrator's
  identity) and can edit metadata and chapters, but publishing a chapter or
  its changes returns `409 conflict` until the novel is restored.

**Genre:** `{"slug", "name", "retired": boolean, "novelCount": integer}`;
`novelCount` counts novels of any status classified under the genre.
`GET /moderation/genres` lists every genre, retired ones included, in display
order. `POST` appends a genre at the end:

- `slug`: lower-case letters and digits in words joined by single hyphens
  (`^[a-z0-9]+(-[a-z0-9]+)*$`), at most 40 characters (`field: slug`). A slug
  that already exists returns `409 conflict`. Slugs never change.
- `name`: whitespace trimmed and collapsed, 1–60 characters, no control or
  format characters (`field: name`).

`PATCH /moderation/genres/{slug}` changes `name` and/or `retired`; a body
with neither returns `field: body`, a `slug` field returns `field: slug`, and
a non-boolean `retired` returns `field: retired`. An unknown slug returns
`404`. A retired genre disappears from `GET /genres` and cannot be newly
assigned to a novel, but novels that have it keep it, authors may resubmit
it, and the catalog `genre` filter still accepts it. Setting `retired` to
`false` brings it back.

### Cover images

Authors upload a cover instead of (or as well as) pasting `coverUrl`. The two
stay separate fields so that saving the metadata form never turns an upload
into an external URL: clients show `coverImageUrl` when it is set and fall
back to `coverUrl`.

| Route | Auth | Request | Response |
| --- | --- | --- | --- |
| `PUT /manuscripts/{novelId}/cover` | `ROLE_EDITOR`, author | Raw image body; `Content-Type: image/jpeg`, `image/png`, or `image/webp` | `200` manuscript novel with the new `coverImageUrl` |
| `DELETE /manuscripts/{novelId}/cover` | `ROLE_EDITOR`, author | – | `204` (also when there is no cover) |
| `GET /manuscripts/{novelId}/cover` | `ROLE_EDITOR`, author | – | `200` image bytes, `Cache-Control: private, no-cache`; `404` without a cover |
| `GET /covers/{novelId}/{sha256}.{ext}` | none | – | `200` image bytes while the novel is publicly visible; else `404` |

Upload rules, checked after the role (`403`) and authorship (`404`, like
every manuscript route), so other writers learn nothing from validation
errors:

| Problem | Status | `error` | `field` |
| --- | --- | --- | --- |
| `Content-Type` missing or not one of the three types (parameters are ignored) | `415` | `unsupported_media_type` | `Content-Type` |
| Empty body | `400` | `validation_error` | `body` |
| Body larger than 2 MiB (2 097 152 bytes); refused by the adapter before authentication, from `Content-Length` or while streaming | `413` | `payload_too_large` | `body` |
| Leading magic bytes are not the declared format (a spoofed `Content-Type`) | `400` | `validation_error` | `body` |
| Not decodable by the declared format's decoder, or truncated | `400` | `validation_error` | `body` |
| Width or height outside 200–4000 pixels, or more than 16 000 000 pixels (no aspect-ratio rule) | `400` | `validation_error` | `body` |
| Any decoder or encoder error, including corrupt EXIF that Pillow cannot read | `400` | `validation_error` | `body` |

An accepted image is decoded and re-encoded in the same format with Pillow:
EXIF (including GPS), XMP, comments, and PNG text chunks are dropped, the EXIF
orientation is applied to the pixels (unreadable EXIF counts as upright), only
the first frame of an animation is kept, and the ICC colour profile is
preserved. Images whose longest side exceeds 1600 pixels are downscaled to
1600 (JPEG uses decoder-side scaling). Encoder settings: JPEG quality 85, PNG
`compress_level` 6 without `optimize`, WebP quality 85 with `method` 1.

Re-encoding cost is bounded by the pixel limit, not the 2 MiB body limit,
because a flat 4000×4000 image compresses to tens of kilobytes. Measured worst
cases (4000×4000, one process per run, Pillow 13, Python 3.12, x86-64): JPEG
about 0.5 s and 40 MB peak memory growth; PNG about 2–2.6 s and 160 MB; WebP
about 4.3–4.7 s and 290 MB (Pillow's WebP decoder holds several full-size
RGBA frames). Give the Lambda function at least 1024 MB of memory (which also
buys more CPU) and a timeout of at least 15 s. The stored object is named by
the SHA-256 of the re-encoded bytes, so each upload gets a new URL and old URLs
stop working; the replaced object is deleted after the novel points at the new
one. Removing the cover or deleting the novel deletes its objects. Metadata
updates (`PATCH /manuscripts/{novelId}`) never change the uploaded cover.

The public route is the only unauthenticated data route, so covers load in
plain `<img>` tags. It serves the novel's *current* cover only while the novel
is publicly visible (published, with a published chapter, not taken down);
drafts, taken-down novels, replaced or unknown hashes, and malformed names all
return the same `404 not_found` JSON. Image responses carry `Content-Type` (the
stored format), `X-Content-Type-Options: nosniff`, `Content-Security-Policy:
default-src 'none'; sandbox`, and `Cross-Origin-Resource-Policy: cross-origin`;
public responses add `Cache-Control: public, max-age=31536000, immutable`.
Because public responses are cacheable for a year, a takedown stops new
fetches but cannot recall copies already held by browsers or shared caches.
Authors preview covers of unpublished novels by fetching
`GET /manuscripts/{novelId}/cover` with their bearer token and showing the
result as a blob URL.

Both adapters refuse request bodies over the route's limit with
`413 payload_too_large` (field `body`) before authentication: 2 MiB for the
cover upload and 3 MiB for every other route. FastAPI checks `Content-Length`
and caps streamed reads; Lambda measures the encoded body before
base64-decoding or parsing it.

`coverImageUrl` is relative to the service root; browser clients prefix it
with their novels API base (for the web app, `/api`). That requires the
proxies to forward `covers`:

- The production Nginx `location ~ ^/api/(novels|library|manuscripts|genres|moderation)(/|$)`
  must add `covers`, and the server (or that location) needs
  `client_max_body_size 3m` because the Nginx default of 1 MiB is below the
  2 MiB upload limit.
- The frontend development proxy (`NOVELS_PATHS` in `api-proxy.config.js`)
  must add `covers`.
- Behind API Gateway, the HTTP API (payload format 2.0) base64-encodes binary
  request bodies and accepts `isBase64Encoded` responses, which the Lambda
  adapter handles; a REST API would also need `image/*` binary media types. A
  JWT authorizer on the gateway must leave `GET /covers/{proxy+}` open.

Storage: the local Compose runner stores covers as files under
`$NOVELS_CHAPTER_CONTENT_DIR/covers/` (the `novels-chapter-content` volume);
runs without that directory keep them in memory. The Lambda composition stores
them in the chapter content bucket under `covers/{novelId}/{sha256}.{ext}`;
the Lambda role needs `s3:PutObject`, `s3:GetObject`, and `s3:DeleteObject` on
`arn:aws:s3:::BUCKET/covers/*`, and `s3:ListBucket` for the `covers/*`
prefix (novel deletion). The bucket stays private.

## SQLAlchemy persistence

Novel persistence stores lightweight metadata only. The `novels` table holds
the title, author ID and name, publication and completion status, ISBN,
synopsis, cover URL, uploaded cover image (hash and media type), timestamps,
last modifier, and the latest administrator decision (moderation state,
reason, administrator, time); `novel_genres` and
`novel_tags` hold the ordered genre slugs and tags; `genres` holds the genres
and whether each is retired; the `chapters` table holds chapter IDs, titles, display order,
publication status and times, word count, and the latest and published body
versions; `reading_progress` holds each reader's chapter and scroll position
per novel. Chapter bodies and cover images
belong in resource/content storage. The resulting schema is documented in
`src/albedo_novels_infrastructure/persistence/schema.sql`.
The baseline ER model and its auth-owned `users` boundary are documented in
[issue #35](https://github.com/pulbhaba/albedo-novels/issues/35).

### Schema migrations

The schema is managed by ordered migrations in
`src/albedo_novels_infrastructure/persistence/migrations.py`. Applied versions
are recorded in the `schema_migrations` table. `initialize_database_schema()`
creates the MySQL database if necessary and applies every pending migration in
order; the local runner calls it at startup when `NOVELS_DB_URL` is set. Each
migration runs in a transaction together with its version row; because MySQL
commits DDL implicitly, every migration also inspects the schema before
changing it, so re-running after an interruption is safe. On MySQL a named
lock (`GET_LOCK`) serializes concurrent starts. Released migrations are never
edited; schema changes add a new migration.

| Version | Change |
| --- | --- |
| `0001` | Create the `novels`, `library_entries`, and `chapters` tables if missing |
| `0002` | Add `chapters.status` (default `draft`, so existing chapters stay private) and its index if missing |
| `0003` | Add novel `synopsis`, `cover_url`, `completion_status` (default `ongoing`), and `author_name` (backfilled from `author_id`); add `chapters.published_at`, backfilled for published chapters from the novel's `updated_at` |
| `0004` | Create `genres` (seeded with the default list), `novel_genres`, and `novel_tags` |
| `0005` | Normalize stored ISBNs; when two novels normalize to the same ISBN, the oldest (`created_at`, then ID) keeps it and the others are set to `null` with a logged warning |
| `0006` | Add chapter `created_at` (backfilled from the novel's `created_at`), `updated_at` (backfilled from `published_at`, else the novel's `updated_at`), `last_published_at` (backfilled from `published_at` for published chapters), `word_count` (default `0`), `published_version`, and `latest_version` |
| `0007` | Create `reading_progress` (`user_id`, `novel_id`, `chapter_id`, `position` double, `updated_at`; primary key `user_id, novel_id`; foreign keys to `novels` and `chapters` with `ON DELETE CASCADE`; indexes on `novel_id` and `chapter_id`) |
| `0008` | Add `chapters.published_word_count` (words in the published body, used by reader views; `NULL` while a draft). Backfilled from `word_count` for published chapters without unpublished changes; the remaining published chapters are backfilled from content storage after migrating (see below) |
| `0009` | Add novel `moderation_state` (default `published`, so every existing novel stays visible), `moderation_reason`, `moderated_by`, `moderated_at`, and an index on `moderation_state`; add `genres.retired` (default false). On MySQL, widen `genres.slug` and `novel_genres.genre_slug` from 32 to 40 characters (the foreign key is dropped for the change and re-created) |
| `0010` | Add novel `cover_image_hash` and `cover_image_type` (both `NULL`: no uploaded cover) |

Migration `0006` cannot read chapter bodies, which live in content storage, so
it leaves `latest_version` `NULL` for existing chapters. A backfill then sets
`latest_version` to the latest stored version (or `0`), gives a published
chapter `published_version` equal to it (what readers were already shown), and
computes `word_count`. It writes only those columns, with a conditional
`UPDATE ... WHERE latest_version IS NULL` under the chapter row lock, so it is
idempotent and never overwrites other changes. The local runner runs it at
startup right after the migrations (`prepare_local_database()`); deployments
run `migrate_mysql_database()` from
`albedo_novels_infrastructure.composition` as a one-off job (migrations plus
backfill from S3). Both also store `published_word_count` for published
chapters that migration `0008` left `NULL` (published chapters with pending
changes, or not yet reconciled), counting the published version in content
storage with a conditional `UPDATE ... WHERE published_word_count IS NULL`.
Until then the reader chapter list counts the published version from content
storage without writing.

Until a chapter is backfilled, read paths (reader and manuscript `GET`s) derive
its versions from content storage without writing anything. Write paths
(draft save, rename, publish, unpublish) first persist the versions the same
way in their own committed transaction, before any newer body is stored, so a
reader can never mistake an unpublished draft for the published version.

The Lambda runner does not migrate at cold start; apply migrations to a
deployed database (by calling `migrate_mysql_database()` from a one-off job,
which also runs the chapter version backfill) before deploying a release that
needs them.

The Lambda runner uses `build_mysql_http_strategies()` to wire the novel,
library, and chapter metadata routes to SQLAlchemy repositories using
`NOVELS_DB_URL` (default:
`mysql+mysqlconnector://root:test_pass@localhost:3306/novels`). The local
runner uses the same MySQL-backed composition when `NOVELS_DB_URL` is set and
keeps the seeded in-memory metadata composition when it is unset. In the
Compose stack, `novels-api` targets the separate `novels` schema on the shared
MySQL server and creates the schema and applies pending migrations at startup. Novel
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
repository. The local server uses `AUTH_ISSUER`, `AUTH_AUDIENCES` (or the legacy
`AUTH_AUDIENCE`), and `AUTH_JWKS_URL`; when auth-api runs in Compose, the JWKS URL is
`http://auth-api:8080/oauth2/jwks`.

## Authentication configuration

The Lambda adapter validates bearer tokens against the auth service's JWKS. Set
these values in the Lambda environment (or in the shell running it):

```text
AUTH_ISSUER=https://auth.example.com
AUTH_AUDIENCES=albedo-client,albedo-mobile
AUTH_JWKS_URL=https://auth.example.com/.well-known/jwks.json
```

`AUTH_AUDIENCES` lists every OAuth client whose tokens the service accepts; a
token is valid when its `aud` claim (string or array) contains any listed
value. When `AUTH_AUDIENCES` is unset or blank, the single-value
`AUTH_AUDIENCE` is used instead. Configuration that yields no audience (for
example `AUTH_AUDIENCES=,`) is rejected at startup. Issuer, signature, and
expiry checks do not depend on the audience list.

Tokens must contain `sub` and `roles` claims; an optional `name` claim supplies
the author's pen name. The adapter accepts a roles array
or a whitespace/comma-separated roles string and exposes the normalized roles to
the framework-free core layer.

## Current Status

The local HTTP adapter and JWT authentication foundation are implemented. Novel persistence and
the remaining use cases are tracked in [`plan.md`](plan.md).
