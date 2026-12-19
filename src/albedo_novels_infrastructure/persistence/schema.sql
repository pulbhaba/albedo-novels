-- Baseline ER model
--
-- users is owned by albedo-auth. This service stores no user rows and treats
-- author_id, last_modified_user_id, and library_entries.user_id as references
-- to auth identities. JWT role claims supply the author/editor/reader roles:
--   users ||--o{ novels          : writes (author_id)
--   users ||--o{ novels          : edits (last_modified_user_id)
--   users ||--o{ library_entries : favorites (user_id)
--   novels ||--o{ library_entries : favorited_by (novel_id)
--
-- Reference only: the schema is created and upgraded by the ordered migrations
-- in migrations.py, recorded in schema_migrations. This file shows the result.
--
-- Novel metadata only. Cover images and chapter content belong in resources/content stores.
CREATE TABLE IF NOT EXISTS schema_migrations (
    version VARCHAR(64) NOT NULL PRIMARY KEY,
    applied_at VARCHAR(64) NOT NULL
);

CREATE TABLE IF NOT EXISTS novels (
    id VARCHAR(255) NOT NULL PRIMARY KEY,
    title VARCHAR(255) NOT NULL,
    author_id VARCHAR(255) NOT NULL,
    status VARCHAR(16) NOT NULL,
    created_at VARCHAR(64) NOT NULL,
    updated_at VARCHAR(64) NOT NULL,
    isbn VARCHAR(32) NULL UNIQUE,
    last_modified_user_id VARCHAR(255) NULL,
    synopsis TEXT NULL,
    cover_url VARCHAR(500) NULL,
    completion_status VARCHAR(16) NOT NULL DEFAULT 'ongoing',
    author_name VARCHAR(255) NULL,
    -- Administrator takedowns (migration 0009): 'published' or 'taken_down',
    -- the reason while taken down, and the acting admin's subject and time of
    -- the last takedown or restore.
    moderation_state VARCHAR(16) NOT NULL DEFAULT 'published',
    moderation_reason VARCHAR(500) NULL,
    moderated_by VARCHAR(255) NULL,
    moderated_at VARCHAR(64) NULL,
    -- The uploaded cover image: SHA-256 of the stored bytes and its media type.
    cover_image_hash VARCHAR(64) NULL,
    cover_image_type VARCHAR(32) NULL,
    CONSTRAINT novels_status_check CHECK (status IN ('draft', 'published')),
    KEY novels_status_created_idx (status, created_at),
    KEY novels_author_created_idx (author_id, created_at),
    KEY novels_moderation_state_idx (moderation_state)
);

CREATE TABLE IF NOT EXISTS library_entries (
    user_id VARCHAR(255) NOT NULL,
    novel_id VARCHAR(255) NOT NULL,
    created_at VARCHAR(64) NOT NULL,
    PRIMARY KEY (user_id, novel_id),
    KEY library_entries_user_created_idx (user_id, created_at),
    CONSTRAINT library_entries_novel_fk FOREIGN KEY (novel_id) REFERENCES novels (id) ON DELETE CASCADE
);

-- Chapter navigation metadata is kept separate from versioned chapter bodies.
CREATE TABLE IF NOT EXISTS chapters (
    id VARCHAR(255) NOT NULL PRIMARY KEY,
    novel_id VARCHAR(255) NOT NULL,
    title VARCHAR(255) NOT NULL,
    display_order INTEGER NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'draft',
    published_at VARCHAR(64) NULL,
    created_at VARCHAR(64) NULL,
    updated_at VARCHAR(64) NULL,
    last_published_at VARCHAR(64) NULL,
    word_count INTEGER NOT NULL DEFAULT 0,
    -- Most recently published body version (kept after unpublishing).
    published_version INTEGER NULL,
    -- Working-draft body version; 0 = no body, NULL = not yet reconciled.
    latest_version INTEGER NULL,
    -- Words in the published body (reader views); NULL while a draft.
    published_word_count INTEGER NULL,
    CONSTRAINT chapters_novel_order_unique UNIQUE (novel_id, display_order),
    CONSTRAINT chapters_status_check CHECK (status IN ('draft', 'published')),
    KEY chapters_novel_status_idx (novel_id, status),
    CONSTRAINT chapters_novel_fk FOREIGN KEY (novel_id) REFERENCES novels (id) ON DELETE CASCADE
);

-- Genres, seeded from DEFAULT_GENRES by migration 0004 and managed by
-- administrators. Retired genres stay on novels but cannot be newly assigned.
CREATE TABLE IF NOT EXISTS genres (
    slug VARCHAR(40) NOT NULL PRIMARY KEY,
    name VARCHAR(64) NOT NULL,
    display_order INTEGER NOT NULL,
    retired BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS novel_genres (
    novel_id VARCHAR(255) NOT NULL,
    genre_slug VARCHAR(40) NOT NULL,
    display_order INTEGER NOT NULL,
    PRIMARY KEY (novel_id, genre_slug),
    KEY novel_genres_genre_idx (genre_slug),
    CONSTRAINT novel_genres_novel_fk FOREIGN KEY (novel_id) REFERENCES novels (id) ON DELETE CASCADE,
    CONSTRAINT novel_genres_genre_fk FOREIGN KEY (genre_slug) REFERENCES genres (slug)
);

-- Tags are stored trimmed and lower-cased.
CREATE TABLE IF NOT EXISTS novel_tags (
    novel_id VARCHAR(255) NOT NULL,
    tag VARCHAR(30) NOT NULL,
    display_order INTEGER NOT NULL,
    PRIMARY KEY (novel_id, tag),
    KEY novel_tags_tag_idx (tag),
    CONSTRAINT novel_tags_novel_fk FOREIGN KEY (novel_id) REFERENCES novels (id) ON DELETE CASCADE
);

-- One reading position per user and novel (migration 0007). position is the
-- scroll fraction 0..1 within the chapter, NULL when not sent.
CREATE TABLE IF NOT EXISTS reading_progress (
    user_id VARCHAR(255) NOT NULL,
    novel_id VARCHAR(255) NOT NULL,
    chapter_id VARCHAR(255) NOT NULL,
    position DOUBLE NULL,
    updated_at VARCHAR(64) NOT NULL,
    PRIMARY KEY (user_id, novel_id),
    KEY reading_progress_novel_idx (novel_id),
    KEY reading_progress_chapter_idx (chapter_id),
    CONSTRAINT reading_progress_novel_fk FOREIGN KEY (novel_id) REFERENCES novels (id) ON DELETE CASCADE,
    CONSTRAINT reading_progress_chapter_fk FOREIGN KEY (chapter_id) REFERENCES chapters (id) ON DELETE CASCADE
);
