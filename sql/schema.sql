PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS schema_info (
    id INTEGER PRIMARY KEY CHECK(id=1),
    version INTEGER NOT NULL CHECK(version=1)
);
INSERT OR IGNORE INTO schema_info(id,version) VALUES(1,1);
CREATE TABLE IF NOT EXISTS corpus_meta (
    id INTEGER PRIMARY KEY CHECK(id=1),
    imported_at TEXT NOT NULL,
    corpus_sha256 TEXT NOT NULL,
    metadata_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vacancies (
    vacancy_id TEXT PRIMARY KEY NOT NULL CHECK(length(vacancy_id)>0 AND vacancy_id NOT GLOB '*[^0-9]*'),
    url TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL CHECK(length(trim(title))>0),
    employer TEXT NOT NULL CHECK(length(trim(employer))>0),
    employer_group TEXT NOT NULL,
    employer_confirmation TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('business','product','data')),
    role_source TEXT NOT NULL,
    level TEXT NOT NULL CHECK(level IN ('junior','middle','senior','unknown')),
    level_source TEXT NOT NULL,
    experience TEXT,
    location TEXT,
    published_at TEXT,
    salary TEXT,
    valid_through TEXT,
    captured_at TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_file TEXT NOT NULL,
    source_sha256 TEXT,
    search_query TEXT,
    manual_reason TEXT,
    description TEXT NOT NULL CHECK(length(trim(description))>0),
    requirement_text TEXT NOT NULL,
    requirement_source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vacancy_tags (
    vacancy_id TEXT NOT NULL REFERENCES vacancies(vacancy_id) ON DELETE CASCADE,
    tag_key TEXT NOT NULL,
    tag TEXT NOT NULL,
    PRIMARY KEY (vacancy_id, tag_key)
);
CREATE INDEX IF NOT EXISTS ix_vacancy_role_level ON vacancies(role, level);
CREATE INDEX IF NOT EXISTS ix_vacancy_employer_group ON vacancies(employer_group);
CREATE VIEW IF NOT EXISTS v_sample_distribution AS
SELECT role, level, level_source, count(*) AS n_vacancies
FROM vacancies GROUP BY role, level, level_source;
