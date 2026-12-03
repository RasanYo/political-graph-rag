-- The federal vote inventory, 2000 -> 2026-11-30. Idempotent: safe to apply again.
-- Filled by scripts/14_vote_inventory.py; sources in docs/vote_inventory_sources.md.
-- RLS is on with no policy, so only the secret key (service_role) reaches them.

create table if not exists public.votes (
    vote_id          text primary key,                -- Federal Chancellery number: '631', '552.1'
    bfs_id           int not null unique,             -- BFS vorlagenId = vote number x 10
    date             date not null,
    title_de         text not null,
    title_fr         text not null,
    type             text not null check (type in (
                         'mandatory_referendum', 'optional_referendum', 'initiative',
                         'counter_proposal', 'tie_break')),
    parent_vote_id   text references public.votes (vote_id),
    double_majority  boolean not null,
    provisional      boolean not null,
    source_url       text not null
);

create table if not exists public.actors (
    actor_code      text primary key,                 -- Swissvotes suffix: 'svp', 'mitte', 'eco'
    name_de         text not null,
    name_fr         text not null,
    kind            text not null check (kind in ('party', 'association', 'conference')),
    wikidata_qid    text,                             -- filled by entity linking, never guessed
    successor_code  text references public.actors (actor_code)
);

create table if not exists public.vote_results (
    vote_id      text not null references public.votes (vote_id),
    level        text not null check (level in ('national', 'canton')),
    unit         text not null,                       -- 'CH' or a lower-case canton code
    eligible     int,
    ballots      int,
    yes_votes    int,
    no_votes     int,
    yes_share    numeric,
    turnout      numeric,
    accepted     boolean,
    cantons_yes  numeric,                             -- national row only
    cantons_no   numeric,                             -- national row only
    primary key (vote_id, level, unit),
    check (level = 'national' or (cantons_yes is null and cantons_no is null))
);

comment on column public.vote_results.yes_share is
    'Percent yes. For a tie-break question: percent preferring the initiative, as in the BFS data.';
comment on column public.vote_results.accepted is
    'National: BFS vorlageAngenommen. Canton: yes_votes > no_votes. For a tie-break: the initiative is preferred.';

create table if not exists public.party_recommendations (
    vote_id         text not null references public.votes (vote_id),
    actor_code      text not null references public.actors (actor_code),
    recommendation  text not null check (recommendation in (
                        'yes', 'no', 'none', 'blank', 'free', 'prefer_counter',
                        'prefer_initiative', 'unknown')),
    raw_code        text not null,                    -- as in the source
    source          text not null default 'swissvotes',
    primary key (vote_id, actor_code)
);

create index if not exists votes_date_idx on public.votes (date);
create index if not exists party_recommendations_actor_idx on public.party_recommendations (actor_code);

alter table public.votes enable row level security;
alter table public.actors enable row level security;
alter table public.vote_results enable row level security;
alter table public.party_recommendations enable row level security;

-- Explicit grants: the secret key works whatever the project's default privileges.
revoke all on public.votes, public.actors, public.vote_results, public.party_recommendations
    from anon, authenticated;
grant select, insert, update, delete
    on public.votes, public.actors, public.vote_results, public.party_recommendations
    to service_role;

notify pgrst, 'reload schema';
