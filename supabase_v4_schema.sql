-- ============================================================================
-- Startup Jobs Intelligence v4.0 — Lean 5-Table Merged Supabase Schema
-- Removed jobs.raw_json & startups.tech_stack_inferred; strict clean plain text,
-- unified social_links JSONB, OSS core-product flag, provenance & error telemetry
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS pgcrypto;

DROP VIEW IF EXISTS public.v_hiring_velocity CASCADE;
DROP VIEW IF EXISTS public.v_companies_with_counts CASCADE;
DROP VIEW IF EXISTS public.jobs_needing_embeddings CASCADE;

DROP TABLE IF EXISTS public.source_snapshots CASCADE;
DROP TABLE IF EXISTS public.ats_review_queue CASCADE;
DROP TABLE IF EXISTS public.job_embeddings CASCADE;
DROP TABLE IF EXISTS public.job_events CASCADE;
DROP TABLE IF EXISTS public.jobs CASCADE;
DROP TABLE IF EXISTS public.ats_boards CASCADE;
DROP TABLE IF EXISTS public.founders CASCADE;
DROP TABLE IF EXISTS public.company_sources CASCADE;
DROP TABLE IF EXISTS public.companies CASCADE;
DROP TABLE IF EXISTS public.startups CASCADE;
DROP TABLE IF EXISTS public.github_action_runs CASCADE;

-- 1. Startups (1 canonical row per normalized root domain, ALL categories kept)
CREATE TABLE public.startups (
    domain                  TEXT PRIMARY KEY,
    name                    TEXT NOT NULL,
    website_url             TEXT NOT NULL,
    yc_slug                 TEXT,
    yc_batch                TEXT DEFAULT '',
    one_liner               TEXT DEFAULT '',
    description             TEXT DEFAULT '',
    primary_category        TEXT NOT NULL DEFAULT 'EnterpriseSaaS',
    sub_categories          TEXT[] NOT NULL DEFAULT '{}',
    smart_tags              TEXT[] NOT NULL DEFAULT '{}',
    use_cases               TEXT[] NOT NULL DEFAULT '{}',
    ai_tier                 TEXT NOT NULL DEFAULT 'non_ai', -- ai_native | ai_enabled | non_ai
    business_model          TEXT DEFAULT 'B2B_SaaS',
    pricing_model           TEXT DEFAULT 'unknown', -- free_open_source | freemium | subscription | usage_based | marketplace_fee | enterprise_custom | unknown
    target_customer         TEXT DEFAULT 'B2B',
    what_sets_it_apart      TEXT DEFAULT '',
    hq_location             TEXT DEFAULT '',
    country                 TEXT DEFAULT '',
    funding_stage           TEXT DEFAULT '',
    total_raised_usd        BIGINT,
    year_founded            INTEGER,
    team_size               INTEGER,
    -- Open Source & GitHub (is_open_source = TRUE only when core product is open-source)
    is_open_source          BOOLEAN NOT NULL DEFAULT FALSE,
    github_url              TEXT DEFAULT '',
    github_stars            INTEGER NOT NULL DEFAULT 0,
    -- Unified Socials & Contact
    social_links            JSONB NOT NULL DEFAULT '{}'::jsonb, -- {linkedin, x, github, youtube, discord, instagram, tiktok, crunchbase, wellfound}
    contact_emails          TEXT[] NOT NULL DEFAULT '{}',
    -- ATS & Careers Detection
    ats_provider            TEXT,
    ats_board_slug          TEXT,
    ats_confidence          INTEGER NOT NULL DEFAULT 0,
    careers_type            TEXT NOT NULL DEFAULT 'unknown', -- ats | custom_website | none | unknown
    careers_url             TEXT DEFAULT '',
    custom_careers_evidence TEXT DEFAULT '',
    -- Liveness, Provenance & Refresh Cadence
    liveness_status         TEXT NOT NULL DEFAULT 'unknown', -- alive | unreachable | unknown
    open_jobs_count         INTEGER NOT NULL DEFAULT 0,
    data_sources            TEXT[] NOT NULL DEFAULT '{}',
    content_hash            TEXT NOT NULL DEFAULT '',
    last_verified_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_enriched_at        TIMESTAMPTZ,
    next_due_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ats_next_due_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_startups_category ON public.startups (primary_category);
CREATE INDEX idx_startups_ai_tier ON public.startups (ai_tier);
CREATE INDEX idx_startups_oss ON public.startups (is_open_source, github_stars DESC);
CREATE INDEX idx_startups_careers_type ON public.startups (careers_type);
CREATE INDEX idx_startups_ats_due ON public.startups (ats_provider, ats_next_due_at);
CREATE INDEX idx_startups_next_due ON public.startups (next_due_at);
CREATE INDEX idx_startups_tags ON public.startups USING GIN (smart_tags);

-- 2. Founders & Current CEOs (multi-founder + X/GitHub/LinkedIn enrichment)
CREATE TABLE public.founders (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    startup_domain    TEXT NOT NULL REFERENCES public.startups(domain) ON DELETE CASCADE,
    name_key          TEXT NOT NULL,
    full_name         TEXT NOT NULL,
    role_type         TEXT NOT NULL DEFAULT 'founder', -- founder | current_ceo | founder_and_ceo | executive
    title             TEXT NOT NULL DEFAULT 'Founder',
    is_current        BOOLEAN NOT NULL DEFAULT TRUE,
    headline          TEXT DEFAULT '',
    location          TEXT DEFAULT '',
    bio               TEXT DEFAULT '',
    avatar_url        TEXT DEFAULT '',
    social_links      JSONB NOT NULL DEFAULT '{}'::jsonb, -- {linkedin, x, github, portfolio, email, substack, youtube}
    past_companies    TEXT[] NOT NULL DEFAULT '{}',
    education         TEXT[] NOT NULL DEFAULT '{}',
    is_repeat_founder BOOLEAN NOT NULL DEFAULT FALSE,
    sources_used      TEXT[] NOT NULL DEFAULT '{}',
    evidence_url      TEXT DEFAULT '',
    confidence        NUMERIC(3,2) NOT NULL DEFAULT 0.90,
    last_verified_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (startup_domain, name_key)
);

CREATE INDEX idx_founders_domain ON public.founders (startup_domain);
CREATE INDEX idx_founders_role ON public.founders (role_type, is_current);

-- 3. Jobs (100% from ATS JSON feeds via ats-scrapers, clean plain text, NO raw_json bloat)
CREATE TABLE public.jobs (
    global_id               TEXT PRIMARY KEY,
    startup_domain          TEXT NOT NULL REFERENCES public.startups(domain) ON DELETE CASCADE,
    ats_type                TEXT NOT NULL,
    ats_slug                TEXT NOT NULL,
    ats_id                  TEXT NOT NULL,
    url                     TEXT NOT NULL,
    apply_url               TEXT NOT NULL,
    title                   TEXT NOT NULL,
    department              TEXT DEFAULT '',
    team                    TEXT DEFAULT '',
    role_family             TEXT NOT NULL DEFAULT 'other',
    seniority               TEXT NOT NULL DEFAULT 'mid',
    employment_type         TEXT DEFAULT '',
    workplace_type          TEXT NOT NULL DEFAULT 'unknown', -- remote | hybrid | onsite | unknown
    is_remote               BOOLEAN NOT NULL DEFAULT FALSE,
    location_raw            TEXT DEFAULT '',
    country_iso             TEXT DEFAULT '',
    region                  TEXT DEFAULT '',
    salary_currency         TEXT,
    salary_period           TEXT,
    salary_min              INTEGER,
    salary_max              INTEGER,
    salary_summary          TEXT DEFAULT '',
    offers_equity           BOOLEAN NOT NULL DEFAULT FALSE,
    required_skills         TEXT[] NOT NULL DEFAULT '{}',
    description_plain       TEXT DEFAULT '',
    -- Provenance & Grace Closure
    data_sources            TEXT[] NOT NULL DEFAULT '{}',
    content_hash            TEXT NOT NULL,
    status                  TEXT NOT NULL DEFAULT 'open', -- open | suspected_closed | closed | unknown
    missed_runs_count       INTEGER NOT NULL DEFAULT 0,
    posted_at               TIMESTAMPTZ,
    first_seen_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_verified_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closed_at               TIMESTAMPTZ,
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_jobs_domain_status ON public.jobs (startup_domain, status);
CREATE INDEX idx_jobs_status_role ON public.jobs (status, role_family);
CREATE INDEX idx_jobs_workplace ON public.jobs (status, workplace_type);
CREATE INDEX idx_jobs_skills ON public.jobs USING GIN (required_skills);
CREATE INDEX idx_jobs_fts ON public.jobs USING GIN (
    to_tsvector('english', coalesce(title, '') || ' ' || coalesce(department, '') || ' ' || coalesce(location_raw, '') || ' ' || left(coalesce(description_plain, ''), 2000))
);

-- 4. ATS Review Queue (50-89 confidence ambiguous matches)
CREATE TABLE public.ats_review_queue (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    startup_domain    TEXT NOT NULL REFERENCES public.startups(domain) ON DELETE CASCADE,
    candidate_ats     TEXT NOT NULL,
    candidate_slug    TEXT NOT NULL,
    board_url         TEXT DEFAULT '',
    confidence_score  INTEGER NOT NULL,
    reason            TEXT NOT NULL,
    sample_job_titles TEXT[] NOT NULL DEFAULT '{}',
    status            TEXT NOT NULL DEFAULT 'pending',
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (startup_domain, candidate_ats, candidate_slug)
);

CREATE INDEX idx_ats_review_status ON public.ats_review_queue (status, confidence_score DESC);

-- 5. Source Snapshots (provenance + content_hash gate to avoid redundant LLM calls)
CREATE TABLE public.source_snapshots (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_type     TEXT NOT NULL,
    entity_id       TEXT NOT NULL,
    source_name     TEXT NOT NULL,
    source_url      TEXT DEFAULT '',
    content_hash    TEXT NOT NULL,
    retrieved_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    raw_json        JSONB DEFAULT '{}'::jsonb,
    UNIQUE (entity_type, entity_id, source_name)
);

-- Telemetry: GitHub Actions run log (status: running | success | partial_failure | failed)
CREATE TABLE public.github_action_runs (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workflow_name    TEXT NOT NULL,
    github_run_id    TEXT,
    github_run_url   TEXT,
    trigger_type     TEXT,
    status           TEXT NOT NULL DEFAULT 'running',
    startups_synced  INTEGER DEFAULT 0,
    founders_synced  INTEGER DEFAULT 0,
    boards_polled    INTEGER DEFAULT 0,
    jobs_opened      INTEGER DEFAULT 0,
    jobs_closed      INTEGER DEFAULT 0,
    jobs_updated     INTEGER DEFAULT 0,
    notes            TEXT,
    run_report       JSONB NOT NULL DEFAULT '{}'::jsonb,
    started_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at      TIMESTAMPTZ,
    duration_seconds NUMERIC(10,2)
);
