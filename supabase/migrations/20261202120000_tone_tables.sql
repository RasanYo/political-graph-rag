-- Result tables of the LLM tone run. Idempotent: safe to apply again.
-- RLS is on with no policy, so only the secret key (service_role) reaches them.

create table if not exists public.tone_runs (
    run_id       text primary key,
    git_commit   text,
    codebook_sha text,
    models       jsonb,
    started_at   timestamptz default now(),
    finished_at  timestamptz,
    status       text
);

create table if not exists public.tone_calls (
    key           text primary key,
    run_id        text references public.tone_runs (run_id),
    article_id    text not null,
    entity        text not null,
    model         text not null,
    served_model  text,
    provider      text,
    condition     text not null check (condition in ('unmasked', 'masked')),
    codebook_sha  text not null,
    label         smallint check (label between -2 and 2),
    is_na         boolean,
    quotes        jsonb,
    quotes_valid  boolean,
    raw           jsonb not null,
    tokens_in     int,
    tokens_out    int,
    error         text,
    created_at    timestamptz default now()
);

create index if not exists tone_calls_article_entity_idx on public.tone_calls (article_id, entity);
create index if not exists tone_calls_model_condition_idx on public.tone_calls (model, condition);

alter table public.tone_runs enable row level security;
alter table public.tone_calls enable row level security;

-- Explicit grants: the secret key works whatever the project's default privileges.
revoke all on public.tone_runs, public.tone_calls from anon, authenticated;
grant select, insert, update, delete on public.tone_runs, public.tone_calls to service_role;

notify pgrst, 'reload schema';
