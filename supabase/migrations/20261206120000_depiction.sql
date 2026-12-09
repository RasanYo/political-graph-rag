-- How each outlet depicts each actor of the 2021 votes, item by item (docs/depiction_spec.md § 4).
-- Filled by scripts/23_depiction.py (phase store). Idempotent: safe to apply again.
-- No quote and no article text here: item values, scores, counts and costs only.
-- RLS is on with no policy, so only the secret key (service_role) reaches them.

create table if not exists public.depiction_calls (
    key            text primary key,                 -- sha256(article, entity, model, condition, replicate, codebook_sha, prompt_sha)
    article_id     text not null references public.articles (article_id) on delete cascade,
    entity_id      text not null references public.entities (entity_id) on delete cascade,
    vote_id        text not null references public.votes (vote_id),
    model          text not null,                    -- slot: deepseek | mistral | gemini | luna (stand-in)
    model_id       text not null,                    -- the OpenRouter model asked
    served_model   text,                             -- the model OpenRouter reports having served
    provider       text,
    condition      text not null check (condition in ('masked', 'unmasked')),
    replicate      smallint not null default 0,
    codebook_sha   text not null,
    prompt_sha     text not null,
    prominence     text check (prominence in ('headline', 'central', 'secondary', 'passing')),
    voice          text check (voice in ('interview', 'quoted', 'none')),
    journalist     text check (journalist in ('-1', '0', '1', 'none')),
    others         text check (others in ('criticism', 'praise', 'both', 'none')),
    rebuttal       boolean,
    outcome        text check (outcome in ('failure', 'success', 'mixed', 'none')),
    competence     text check (competence in ('-1', '0', '1', 'none')),
    integrity      text check (integrity in ('-1', '0', '1', 'none')),
    headline_frame text check (headline_frame in ('-1', '0', '1', 'none')),
    position       text check (position in ('yes', 'no', 'mixed', 'unstated')),
    overall        text check (overall in ('-2', '-1', '0', '1', '2', 'n/a')),
    index_all      double precision,                 -- unweighted mean of the six index items present
    index          double precision,                 -- the same over the items kept by the agreement rule (§ 3.6)
    leak_count     int,                              -- masked calls only
    n_voided       int not null default 0,           -- items voided by the quote check
    voided         text,                             -- 'item:missing|not_found', comma-separated
    error          text,                             -- not null: invalid call, every item null
    input_tokens   int,
    output_tokens  int,
    cost           double precision not null,
    check (error is null or (prominence is null and overall is null))
);

comment on table public.depiction_calls is
    'One LLM call per (article, entity, model, condition, replicate), 2021 votes. A voided item is null; an invalid call (error not null) has every item null. index is null for passing or when no index item is present. Spec docs/depiction_spec.md, codebook docs/depiction_codebook.md.';

create index if not exists depiction_calls_pair_idx
    on public.depiction_calls (article_id, entity_id, condition, replicate);

alter table public.depiction_calls enable row level security;
revoke all on public.depiction_calls from anon, authenticated;

-- A value given by 2 or more calls; 'split' when 2+ answers but no such value;
-- null when fewer than 2 answers. Same rule as mediapos.depiction.majority.
create or replace function public.depiction_majority(vals text[])
returns text
language sql
immutable
set search_path = ''
as $$
    select case
        when (select count(*) from unnest(vals) v where v is not null) < 2 then null
        else coalesce(
            (select v from unnest(vals) v where v is not null
             group by v having count(*) >= 2 order by count(*) desc, v limit 1),
            'split')
    end
$$;

-- One row per (article, entity, condition, replicate), for one codebook and
-- prompt hash. Same rules as the Python pair table of scripts/23_depiction.py
-- (mediapos.depiction.aggregate_index / aggregate_overall / majority):
--   a call counts when error is null;
--   index = median of the models' index, null if fewer than 2; mean alongside;
--   overall = median of the labels other than n/a when 2+, is_na when 2+ n/a;
--   each item: majority of 2, else split.
create or replace view public.depiction_pairs with (security_invoker = true) as
with ok as (
    select * from public.depiction_calls where error is null
)
select article_id, entity_id, condition, replicate, codebook_sha, prompt_sha,
    max(vote_id) as vote_id,
    max(index) filter (where model = 'deepseek') as index_deepseek,
    max(index) filter (where model = 'mistral')  as index_mistral,
    max(index) filter (where model = 'gemini')   as index_gemini,
    max(index) filter (where model = 'luna')     as index_luna,
    case when count(index) >= 2
         then percentile_cont(0.5) within group (order by index) end as index,
    case when count(index) >= 2 then avg(index) end as index_mean,
    count(index)::int as n_index,
    case when count(index_all) >= 2
         then percentile_cont(0.5) within group (order by index_all) end as index_all,
    case when count(*) filter (where overall <> 'n/a') >= 2
         then percentile_cont(0.5) within group (order by overall::int)
              filter (where overall <> 'n/a') end as overall,
    count(*) filter (where overall = 'n/a') >= 2 as overall_is_na,
    (count(*) filter (where overall <> 'n/a'))::int as n_overall,
    max(leak_count) as leak_count,
    public.depiction_majority(array_agg(prominence))     as maj_prominence,
    public.depiction_majority(array_agg(voice))          as maj_voice,
    public.depiction_majority(array_agg(journalist))     as maj_journalist,
    public.depiction_majority(array_agg(others))         as maj_others,
    public.depiction_majority(array_agg(outcome))        as maj_outcome,
    public.depiction_majority(array_agg(competence))     as maj_competence,
    public.depiction_majority(array_agg(integrity))      as maj_integrity,
    public.depiction_majority(array_agg(headline_frame)) as maj_headline_frame,
    public.depiction_majority(array_agg(position))       as maj_position,
    count(*)::int as n_valid
from ok
group by article_id, entity_id, condition, replicate, codebook_sha, prompt_sha;

revoke all on public.depiction_pairs from anon, authenticated;
grant select on public.depiction_pairs to service_role;

notify pgrst, 'reload schema';
