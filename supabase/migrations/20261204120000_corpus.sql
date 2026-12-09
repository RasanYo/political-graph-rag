-- The continuous Swissdox pull, 2017-01-01 -> 2026-11-30. Idempotent: safe to apply again.
-- Filled by scripts/18_corpus_to_parquet.py; spec in docs/continuous_pull_spec.md.
-- No article text here: counts, codes, dates and hashes only.
-- RLS is on with no policy, so only the secret key (service_role) reaches them.

create table if not exists public.corpus_pulls (
    quarter          text primary key check (quarter ~ '^[0-9]{4}Q[1-4]$'),  -- '2017Q1'
    date_from        date not null,                   -- inclusive, local date as Swissdox filters
    date_to          date not null,                   -- inclusive
    query_id         text not null,
    query_yaml       text not null,
    codes            text[] not null,
    submitted_at     timestamptz not null,
    finished_on      timestamp,                       -- as /status reports it, zone unstated
    n_articles       int not null check (n_articles >= 0),
    archive_bytes    bigint not null check (archive_bytes > 0),
    archive_sha256   text not null,
    parquet_sha256   text not null,
    storage_path     text not null,                   -- object in the private `corpus` bucket
    git_commit       text not null,                   -- commit the query was submitted from
    check (date_from <= date_to)
);

create table if not exists public.outlet_month_counts (
    medium_code   text not null,
    month         date not null check (extract(day from month) = 1),
    n_articles    int not null check (n_articles >= 0),
    n_chars       bigint not null check (n_chars >= 0),    -- sum of char_count
    n_unique_ids  int not null check (n_unique_ids <= n_articles),
    quarter       text not null references public.corpus_pulls (quarter),
    primary key (medium_code, month)
);

comment on table public.outlet_month_counts is
    'Articles per Swissdox code and local calendar month. A month with no article is a row with 0, never a missing row.';

create index if not exists outlet_month_counts_quarter_idx on public.outlet_month_counts (quarter);

alter table public.corpus_pulls enable row level security;
alter table public.outlet_month_counts enable row level security;

-- Explicit grants: the secret key works whatever the project's default privileges.
revoke all on public.corpus_pulls, public.outlet_month_counts from anon, authenticated;
grant select, insert, update, delete
    on public.corpus_pulls, public.outlet_month_counts
    to service_role;

notify pgrst, 'reload schema';
