-- Memory for ProductCrew. Paste this into the Supabase SQL editor and run it once. It is safe to run again.

create extension if not exists vector with schema extensions;

-- Episodic memory: one row per finished run.
create table if not exists public.memory_episodes (
  run_id text primary key,
  created_at timestamptz not null default now(),
  idea text not null,                        -- after personal data removal
  summary text not null,
  requirements jsonb not null default '[]',  -- requirement titles
  unresolved jsonb not null default '[]',    -- unresolved issues
  consolidated boolean not null default false  -- true once the summariser has read it
);
create index if not exists memory_episodes_created on public.memory_episodes (created_at desc);

-- Semantic memory: lasting facts, searched by meaning.
create table if not exists public.memory_facts (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  fact text not null unique,
  embedding extensions.vector(768) not null,  -- must match EMBEDDING_SIZE in productcrew/model.py
  embedding_model text not null               -- vectors from different models cannot be compared
);

-- Row level security with no policies: public keys can read and write nothing.
-- The program uses the secret key, which acts as service_role and is not limited by row level security.
alter table public.memory_episodes enable row level security;
alter table public.memory_facts enable row level security;
revoke all on public.memory_episodes, public.memory_facts from anon, authenticated;
-- Newer Supabase projects do not give the REST interface access to new tables by themselves.
grant select, insert, update, delete on public.memory_episodes, public.memory_facts to service_role;

-- The closest facts by cosine distance.
create or replace function public.match_memory_facts(
  query_embedding extensions.vector(768), match_count int, model_name text)
returns table (fact text, similarity float)
language sql stable
set search_path = public, extensions
as $$
  select f.fact, 1 - (f.embedding <=> query_embedding)
  from public.memory_facts f
  where f.embedding_model = model_name
  order by f.embedding <=> query_embedding
  limit least(match_count, 20);
$$;
revoke execute on function public.match_memory_facts(extensions.vector, int, text) from public, anon, authenticated;
grant execute on function public.match_memory_facts(extensions.vector, int, text) to service_role;

notify pgrst, 'reload schema';  -- makes the REST interface see the new tables at once
