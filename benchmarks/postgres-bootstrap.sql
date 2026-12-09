-- Minimal Supabase schema prerequisites for a fresh, disposable PostgreSQL database.
-- This deliberately excludes Supabase's auth, storage, and realtime services.
\set ON_ERROR_STOP on
select current_database() = 'zoin_benchmark' as is_benchmark_database \gset
\if :is_benchmark_database
\else
  \echo 'Use the disposable zoin_benchmark database.'
  \quit
\endif
create role anon noinherit;
create role authenticated noinherit;
create schema auth;
create table auth.users (
    id uuid primary key,
    email text not null unique,
    raw_user_meta_data jsonb not null default '{}'::jsonb
);
create function auth.uid() returns uuid language sql stable
as $$
    select coalesce(
        nullif(current_setting('request.jwt.claim.sub', true), ''),
        nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub'
    )::uuid
$$;
grant usage on schema auth to anon, authenticated;
create schema storage;
create table storage.buckets (
    id text primary key, name text not null, public boolean,
    file_size_limit bigint, allowed_mime_types text[]
);
create table storage.objects (id uuid primary key default gen_random_uuid(), bucket_id text, name text);
alter table storage.objects enable row level security;
create function storage.foldername(name text) returns text[] language sql immutable
as $$ select string_to_array(name, '/') $$;
create schema extensions;
create extension pgcrypto with schema extensions;
create publication supabase_realtime;
