create table if not exists public.excal_peer_registry (
    node_id text primary key
        check (length(node_id) between 1 and 128),
    host text not null
        check (length(host) between 1 and 253),
    port integer not null
        check (port between 1 and 65535),
    services bigint not null default 0,
    user_agent text not null default '',
    version integer not null default 0,
    last_seen timestamptz not null default now(),
    created_at timestamptz not null default now()
);

create index if not exists excal_peer_registry_last_seen_idx
    on public.excal_peer_registry (last_seen desc);

alter table public.excal_peer_registry enable row level security;
revoke all on table public.excal_peer_registry from anon, authenticated;
grant select, insert, update, delete
    on table public.excal_peer_registry to service_role;
