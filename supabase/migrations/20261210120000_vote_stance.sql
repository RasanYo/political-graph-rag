-- Vote axes and article stance, 2021 votes (docs/vote_stance_spec.md § 5).
-- Filled by scripts/28_vote_axes.py and scripts/29_article_stance.py (phase store).
-- Idempotent: safe to apply again.
-- No article text, no quote and no model reason about an article here.
-- RLS is on with no policy, so only the secret key (service_role) reaches them.

-- Kept (majority) values per vote. Null = n/a or split; axes_status says which.
alter table public.votes
    add column if not exists lr               smallint check (lr in (-1, 0, 1)),
    add column if not exists welfare          smallint check (welfare in (-1, 0, 1)),
    add column if not exists environment      smallint check (environment in (-1, 0, 1)),
    add column if not exists eu_openness      smallint check (eu_openness in (-1, 0, 1)),
    add column if not exists migration        smallint check (migration in (-1, 0, 1)),
    add column if not exists economy          smallint check (economy in (-1, 0, 1)),
    add column if not exists axes_status      jsonb,
    add column if not exists axes_codebook_sha text,
    add column if not exists axes_models      text[],
    add column if not exists axes_coded_at    timestamptz;

comment on column public.votes.axes_status is
    'Per axis: {"status": "unanimous"|"majority"|"split", "na": bool}. A null axis value is n/a when na is true, split when status is split. Spec docs/vote_stance_spec.md § 4.1.';

-- The models of the run: the three slots in use, and the stand-in if it replaced one.
create table if not exists public.vote_stance_models (
    slot        text primary key,                    -- gptoss | glm | kimi | deepseek (stand-in)
    model_id    text not null,                       -- the Swiss AI model id asked
    active      boolean not null,                    -- counted in the majority
    note        text
);

create table if not exists public.vote_axis_calls (
    key             text primary key,                -- sha256(vote_id, model, replicate, codebook_sha, prompt_sha)
    vote_id         text not null references public.votes (vote_id),
    model           text not null references public.vote_stance_models (slot),
    served_model    text,
    replicate       smallint not null default 0,
    codebook_sha    text not null,
    prompt_sha      text not null,
    left_right      text check (left_right in ('-1', '0', '1')),
    welfare         text check (welfare in ('-1', '0', '1', 'n/a')),
    environment     text check (environment in ('-1', '0', '1', 'n/a')),
    eu_openness     text check (eu_openness in ('-1', '0', '1', 'n/a')),
    migration       text check (migration in ('-1', '0', '1', 'n/a')),
    economy         text check (economy in ('-1', '0', '1', 'n/a')),
    reasons         jsonb,                           -- the model's reasons about the vote; no article text
    error           text,                            -- not null: invalid call, every value null
    input_tokens    int,
    output_tokens   int,
    reasoning_tokens int,
    latency_s       double precision,
    created_at      timestamptz not null default now(),
    check (error is null or (left_right is null and welfare is null and environment is null
                             and eu_openness is null and migration is null and economy is null))
);

create table if not exists public.article_stance_calls (
    key             text primary key,                -- sha256(article_id, vote_id, model, replicate, codebook_sha, prompt_sha)
    article_id      text not null,
    vote_id         text not null,
    model           text not null references public.vote_stance_models (slot),
    served_model    text,
    replicate       smallint not null default 0,
    codebook_sha    text not null,
    prompt_sha      text not null,
    label           text check (label in ('pro', 'con', 'mixed', 'neutral', 'no_argument')),
    quote_ok        boolean,                         -- evidence found verbatim; null for no_argument or invalid
    error           text,                            -- not null: invalid call, label null
    input_tokens    int,
    output_tokens   int,
    reasoning_tokens int,
    latency_s       double precision,
    created_at      timestamptz not null default now(),
    foreign key (article_id, vote_id) references public.article_votes (article_id, vote_id) on delete cascade,
    check (error is null or label is null)
);

comment on table public.article_stance_calls is
    'One LLM call per (article, vote, model, replicate), 2021 votes. No evidence quote and no reason: those hold article text and stay in the private bucket. Spec docs/vote_stance_spec.md, codebook docs/vote_stance_codebook.md.';

create index if not exists article_stance_calls_pair_idx
    on public.article_stance_calls (article_id, vote_id, replicate);
create index if not exists vote_axis_calls_vote_idx on public.vote_axis_calls (vote_id);

-- Kept label per (article, vote), replicate 0, active models only (spec § 4.2).
create or replace view public.article_stance with (security_invoker = on) as
with c as (
    select a.article_id, a.vote_id, a.model, a.label
    from public.article_stance_calls a
    join public.vote_stance_models m on m.slot = a.model and m.active
    where a.replicate = 0 and a.error is null and a.label is not null
),
n as (
    select article_id, vote_id, count(*) as n_valid,
           jsonb_object_agg(model, label) as labels
    from c group by article_id, vote_id
),
k as (
    select article_id, vote_id, label, count(*) as votes
    from c group by article_id, vote_id, label
),
top as (
    select distinct on (article_id, vote_id) article_id, vote_id, label, votes
    from k order by article_id, vote_id, votes desc, label
)
select n.article_id, n.vote_id, n.labels, n.n_valid,
       case when top.votes >= 2 then top.label end as label,
       case when top.votes >= 2 then
           case top.label when 'pro' then 1 when 'con' then -1
                          when 'no_argument' then null else 0 end
       end::smallint as value,
       case when n.n_valid < 2 then 'incomplete'
            when top.votes = 3 then 'unanimous'
            when top.votes = 2 then 'majority'
            else 'split' end as status
from n join top using (article_id, vote_id);

alter table public.vote_stance_models enable row level security;
alter table public.vote_axis_calls enable row level security;
alter table public.article_stance_calls enable row level security;

revoke all on public.vote_stance_models, public.vote_axis_calls, public.article_stance_calls,
              public.article_stance
    from anon, authenticated;
grant select, insert, update, delete
    on public.vote_stance_models, public.vote_axis_calls, public.article_stance_calls
    to service_role;
grant select on public.article_stance to service_role;

notify pgrst, 'reload schema';
