create role resolver_api login password 'resolver_api';
create role resolver_worker login password 'resolver_worker';
create role resolver_projector login password 'resolver_projector';
create role resolver_readonly login password 'resolver_readonly';

grant connect on database resolver to resolver_api, resolver_worker, resolver_projector, resolver_readonly;
grant usage, create on schema public to resolver_admin;
alter default privileges for role resolver_admin in schema public grant select on tables to resolver_readonly;
alter default privileges for role resolver_admin in schema public grant select, insert, update on tables to resolver_api;
alter default privileges for role resolver_admin in schema public grant select, insert, update on tables to resolver_worker;
alter default privileges for role resolver_admin in schema public grant select, insert, update on tables to resolver_projector;
alter default privileges for role resolver_admin in schema public grant usage, select on sequences to resolver_api, resolver_worker, resolver_projector;
