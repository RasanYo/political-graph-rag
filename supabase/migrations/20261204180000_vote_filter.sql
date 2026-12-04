-- Articles kept by the vote filter, 2020-2024. Idempotent: safe to apply again.
-- Filled by scripts/21_store_vote_filter.py from data/out/vote_filter_labels_exploratory.parquet
-- (spec docs/vote_filter_spec.md; labels accepted by the user although they miss the
-- recall bar, see data/out/vote_filter.json `user_decision`).
-- No article text here: ids, codes, dates and labels only. The text stays in the
-- quarterly Parquet files of the continuous pull.
-- RLS is on with no policy, so only the secret key (service_role) reaches them.

create table if not exists public.articles (
    article_id    text primary key,                 -- Swissdox `id`
    medium_code   text not null,
    pubtime       timestamptz not null,
    local_date    date not null,                    -- pubtime in Europe/Zurich
    language      text not null,
    quarter       text not null check (quarter ~ '^[0-9]{4}Q[1-4]$')  -- Parquet file holding the text
);

create table if not exists public.article_votes (
    article_id    text not null references public.articles (article_id) on delete cascade,
    vote_id       text not null references public.votes (vote_id),
    voting_day    date not null,
    lag_days      int not null,                     -- local_date - voting_day (negative = before)
    model         text not null,
    cut           int not null,
    prompt_hash   text not null,
    labels_sha256 text not null,                    -- the labels file these rows come from
    primary key (article_id, vote_id)
);

comment on table public.article_votes is
    'One row per article kept by the vote filter (main subject = that proposal). Roundups and passing mentions are not here; they stay in the labels file.';

create index if not exists article_votes_vote_idx on public.article_votes (vote_id);
create index if not exists articles_medium_date_idx on public.articles (medium_code, local_date);

alter table public.articles enable row level security;
alter table public.article_votes enable row level security;

revoke all on public.articles, public.article_votes from anon, authenticated;
grant select, insert, update, delete
    on public.articles, public.article_votes
    to service_role;

notify pgrst, 'reload schema';
