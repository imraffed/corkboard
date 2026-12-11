-- Corkboard: database and storage setup for Supabase.
-- Paste this whole file into the Supabase dashboard's SQL Editor and click Run.
-- It is safe to run again: it only creates what is missing and resets the rules.

-- ---------- boards ----------
-- One row per board. Each person only ever sees their own rows (row level security below).
create table if not exists public.boards (
  id          uuid primary key default gen_random_uuid(),
  user_id     uuid not null default auth.uid() references auth.users (id) on delete cascade,
  title       text not null default 'Untitled board' check (char_length(title) between 1 and 120),
  data        jsonb not null default '{}'::jsonb,   -- notes, links, photos, strings, view
  summary     jsonb not null default '{}'::jsonb,   -- small sketch for the board list
  rev         integer not null default 1,           -- bumps on every save; stops stale tabs overwriting
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now(),
  deleted_at  timestamptz                            -- set when deleted; the row is kept so it can be restored
);

create index if not exists boards_user_updated on public.boards (user_id, updated_at desc);

alter table public.boards enable row level security;

drop policy if exists "boards: read own"   on public.boards;
drop policy if exists "boards: add own"    on public.boards;
drop policy if exists "boards: change own" on public.boards;
drop policy if exists "boards: remove own" on public.boards;

create policy "boards: read own" on public.boards
  for select to authenticated using ((select auth.uid()) = user_id);
create policy "boards: add own" on public.boards
  for insert to authenticated with check ((select auth.uid()) = user_id);
create policy "boards: change own" on public.boards
  for update to authenticated using ((select auth.uid()) = user_id) with check ((select auth.uid()) = user_id);
create policy "boards: remove own" on public.boards
  for delete to authenticated using ((select auth.uid()) = user_id);

revoke all on public.boards from anon;
grant select, insert, update, delete on public.boards to authenticated;

-- Keep updated_at honest (set by the database, not the browser).
create or replace function public.boards_touch() returns trigger
language plpgsql set search_path = '' as $$
begin
  new.updated_at := now();
  return new;
end $$;

drop trigger if exists boards_touch on public.boards;
create trigger boards_touch before update on public.boards
  for each row execute function public.boards_touch();

-- ---------- photos and link thumbnails ----------
-- A private bucket. Files live under <user id>/..., and each person can only reach their own folder.
-- The page shows them through signed links that expire after a week.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('corkboard', 'corkboard', false, 15728640,
        array['image/jpeg','image/png','image/gif','image/webp','image/svg+xml',
              'image/x-icon','image/vnd.microsoft.icon','image/avif','image/bmp'])
on conflict (id) do update
  set public = excluded.public,
      file_size_limit = excluded.file_size_limit,
      allowed_mime_types = excluded.allowed_mime_types;

drop policy if exists "corkboard: read own files"   on storage.objects;
drop policy if exists "corkboard: add own files"    on storage.objects;
drop policy if exists "corkboard: change own files" on storage.objects;
drop policy if exists "corkboard: remove own files" on storage.objects;

create policy "corkboard: read own files" on storage.objects
  for select to authenticated
  using (bucket_id = 'corkboard' and (storage.foldername(name))[1] = (select auth.uid())::text);
create policy "corkboard: add own files" on storage.objects
  for insert to authenticated
  with check (bucket_id = 'corkboard' and (storage.foldername(name))[1] = (select auth.uid())::text);
create policy "corkboard: change own files" on storage.objects
  for update to authenticated
  using (bucket_id = 'corkboard' and (storage.foldername(name))[1] = (select auth.uid())::text)
  with check (bucket_id = 'corkboard' and (storage.foldername(name))[1] = (select auth.uid())::text);
create policy "corkboard: remove own files" on storage.objects
  for delete to authenticated
  using (bucket_id = 'corkboard' and (storage.foldername(name))[1] = (select auth.uid())::text);
