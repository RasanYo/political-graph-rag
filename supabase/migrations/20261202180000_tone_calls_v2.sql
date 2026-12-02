-- tone_calls v2 (docs/tone_llm_spec.md § 4) and the tone_pairs view.
-- Idempotent: safe to apply again, before or after
-- scripts/13_backfill_v2_columns.py.
--
-- The first scoring run happened before this migration could be applied, so
-- the table is NOT empty: every v2 field was written into raw->'_v2'. The new
-- columns are therefore added nullable; 13_backfill_v2_columns.py fills them
-- from raw->'_v2', and the NOT NULL constraints are set at the end of this
-- file only once no row is left without a value. Apply, backfill, then apply
-- again (07_apply_migrations.py reapplies everything) to get the constraints.
--
-- Two columns beyond the spec: medium_code and pubtime. The view must return
-- them and there is no articles table in the database to join.

alter table public.tone_calls add column if not exists cues jsonb;
alter table public.tone_calls add column if not exists n_quotes int;
alter table public.tone_calls add column if not exists n_quotes_valid int;
alter table public.tone_calls add column if not exists leak_count int;
alter table public.tone_calls add column if not exists replicate smallint;
alter table public.tone_calls add column if not exists prompt_sha text;
alter table public.tone_calls add column if not exists medium_code text;
alter table public.tone_calls add column if not exists pubtime timestamptz;

-- quotes_valid is replaced by n_quotes / n_quotes_valid. Dropped only once
-- the backfill has run, so the v1 value is never the only copy left.
do $$
begin
    if exists (select 1 from information_schema.columns
               where table_schema = 'public' and table_name = 'tone_calls'
                 and column_name = 'quotes_valid')
       and not exists (select 1 from public.tone_calls where prompt_sha is null)
    then
        drop view if exists public.tone_pairs;
        alter table public.tone_calls drop column quotes_valid;
    end if;
end $$;

do $$
begin
    if not exists (select 1 from public.tone_calls
                   where prompt_sha is null or replicate is null) then
        alter table public.tone_calls alter column replicate set default 0;
        alter table public.tone_calls alter column replicate set not null;
        alter table public.tone_calls alter column prompt_sha set not null;
    end if;
end $$;

create index if not exists tone_calls_replicate_idx on public.tone_calls (replicate);

-- One row per (article, entity, replicate), for one codebook and prompt hash:
-- the pilot (draft codebook) never mixes with the frozen run. Same rules as
-- mediapos.tone_llm.pair_table, which computes it in Python too:
--   a call counts when error is null; is_na rows are "n/a";
--   n_valid = valid non-n/a labels; is_na = at least 2 "n/a";
--   median and mean over valid non-n/a labels, null if n_valid < 2.
-- Per-model columns hold the valid non-n/a label, null otherwise. luna is the
-- spec's stand-in for qwen; its columns stay null unless it was used.
create or replace view public.tone_pairs with (security_invoker = true) as
with ok as (
    select article_id, entity, replicate, codebook_sha, prompt_sha, condition,
           model, medium_code, pubtime, leak_count,
           case when error is null and is_na is not true then label end as lab,
           (error is null and is_na is true) as na
    from public.tone_calls
),
agg as (
    select article_id, entity, replicate, codebook_sha, prompt_sha,
        max(medium_code) as medium_code,
        min(pubtime) as pubtime,
        max(lab) filter (where condition = 'unmasked' and model = 'haiku')   as u_haiku,
        max(lab) filter (where condition = 'unmasked' and model = 'mistral') as u_mistral,
        max(lab) filter (where condition = 'unmasked' and model = 'qwen')    as u_qwen,
        max(lab) filter (where condition = 'unmasked' and model = 'luna')    as u_luna,
        max(lab) filter (where condition = 'masked' and model = 'haiku')     as m_haiku,
        max(lab) filter (where condition = 'masked' and model = 'mistral')   as m_mistral,
        max(lab) filter (where condition = 'masked' and model = 'qwen')      as m_qwen,
        max(lab) filter (where condition = 'masked' and model = 'luna')      as m_luna,
        count(lab) filter (where condition = 'unmasked') as u_n_valid,
        count(lab) filter (where condition = 'masked')   as m_n_valid,
        count(*) filter (where condition = 'unmasked' and na) >= 2 as u_is_na,
        count(*) filter (where condition = 'masked' and na) >= 2   as m_is_na,
        percentile_cont(0.5) within group (order by lab)
            filter (where condition = 'unmasked' and lab is not null) as u_med,
        percentile_cont(0.5) within group (order by lab)
            filter (where condition = 'masked' and lab is not null)   as m_med,
        avg(lab) filter (where condition = 'unmasked') as u_avg,
        avg(lab) filter (where condition = 'masked')   as m_avg,
        max(leak_count) filter (where condition = 'masked') as m_leak_count
    from ok
    group by article_id, entity, replicate, codebook_sha, prompt_sha
)
select article_id, entity, replicate, codebook_sha, prompt_sha, medium_code, pubtime,
    u_haiku, u_mistral, u_qwen, u_luna, m_haiku, m_mistral, m_qwen, m_luna,
    case when u_n_valid >= 2 then u_med end as u_median,
    case when u_n_valid >= 2 then u_avg::float8 end as u_mean,
    u_n_valid, u_is_na,
    case when m_n_valid >= 2 then m_med end as m_median,
    case when m_n_valid >= 2 then m_avg::float8 end as m_mean,
    m_n_valid, m_is_na,
    case when u_n_valid >= 2 and m_n_valid >= 2 then u_med - m_med end as delta_median,
    m_leak_count
from agg;

revoke all on public.tone_pairs from anon, authenticated;
grant select on public.tone_pairs to service_role;

notify pgrst, 'reload schema';
