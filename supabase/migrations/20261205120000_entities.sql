-- Entities in the 2021 vote-filtered articles, linked to Wikidata. Idempotent: safe to apply again.
-- Filled by scripts/22_ner.py (spec docs/ner_spec.md).
-- No article text and no surface string here: an entity without a Wikidata QID is
-- stored under a hashed id ('x:' + 12 hex), never under its spelling.
-- RLS is on with no policy, so only the secret key (service_role) reaches them.

create table if not exists public.entities (
    entity_id    text primary key,                  -- a QID, or 'x:<hash>' when unlinked
    qid          text check (qid ~ '^Q[0-9]+$'),
    label_de     text,                              -- Wikidata label, null when unlinked
    label_fr     text,
    type         text not null check (type in ('person', 'organization')),
    actor_code   text references public.actors (actor_code),
    party_qids   text[],                            -- persons: Wikidata P102 without an end date
    mentions     int not null,
    articles     int not null,
    check ((qid is null) = (entity_id like 'x:%'))
);

create table if not exists public.article_entities (
    article_id   text not null references public.articles (article_id) on delete cascade,
    entity_id    text not null references public.entities (entity_id) on delete cascade,
    mentions     int not null check (mentions > 0),
    role         text check (role in ('participant', 'third_party')),  -- null: no answer
    primary key (article_id, entity_id)
);

create table if not exists public.vote_entities (
    vote_id               text not null references public.votes (vote_id),
    entity_id             text not null references public.entities (entity_id) on delete cascade,
    articles              int not null,
    mentions              int not null,
    participant_articles  int not null,               -- articles whose role call says participant
    participant_share     double precision not null,
    recommendation        text not null check (recommendation in (
                              'yes', 'no', 'free', 'blank', 'prefer_counter',
                              'prefer_initiative', 'none')),
    party_recommendation  text,                       -- persons: 'party_code:recommendation', comma-separated
    by_recommendation     boolean not null,           -- the recommendation states a side (5a)
    label                 text not null check (label in ('participant', 'third_party')),
    primary key (vote_id, entity_id)
);

comment on table public.vote_entities is
    'Entity x proposal (2021). label = participant if by_recommendation or participant_articles > 0, else third_party (docs/ner_spec.md, section 5). Membership of a recommending party (party_recommendation) does not make a participant.';

create index if not exists article_entities_entity_idx on public.article_entities (entity_id);
create index if not exists vote_entities_entity_idx on public.vote_entities (entity_id);

-- Outlet x entity x vote x month counts, for the 2021 votes.
create or replace view public.outlet_entity_vote_month
with (security_invoker = true) as
select a.medium_code,
       ae.entity_id,
       av.vote_id,
       date_trunc('month', a.local_date)::date as month,
       count(distinct ae.article_id)           as articles,
       sum(ae.mentions)::int                   as mentions,
       count(distinct ae.article_id) filter (where ae.role = 'participant') as participant_articles
from public.article_entities ae
join public.articles a       on a.article_id = ae.article_id
join public.article_votes av on av.article_id = ae.article_id
where av.voting_day between '2021-01-01' and '2021-12-31'
group by a.medium_code, ae.entity_id, av.vote_id, date_trunc('month', a.local_date);

alter table public.entities enable row level security;
alter table public.article_entities enable row level security;
alter table public.vote_entities enable row level security;

revoke all on public.entities, public.article_entities, public.vote_entities,
              public.outlet_entity_vote_month from anon, authenticated;
grant select, insert, update, delete
    on public.entities, public.article_entities, public.vote_entities
    to service_role;
grant select on public.outlet_entity_vote_month to service_role;

notify pgrst, 'reload schema';
