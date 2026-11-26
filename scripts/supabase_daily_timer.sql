-- Daily timer in Supabase: at 04:00 UTC (05:00 Lagos) it presses "Run workflow" on daily.yml.
-- Paste into Supabase > SQL Editor and run. Needs the Vault secret `github_dispatch_token`
-- (a fine-grained GitHub token: this repo only, Actions read and write). No secret lives in this file.

create extension if not exists pg_cron;
create extension if not exists pg_net;

-- Step 1: one-off test. Fires within a minute, starts the daily run once, then removes itself.
select cron.schedule(
  'uspire-daily-test',
  '* * * * *',
  $$
  select net.http_post(
    url := 'https://api.github.com/repos/QuinnDavids/uspire-data-engine/actions/workflows/daily.yml/dispatches',
    headers := jsonb_build_object(
      'Authorization', 'Bearer ' || (select decrypted_secret from vault.decrypted_secrets where name = 'github_dispatch_token'),
      'Accept', 'application/vnd.github+json',
      'X-GitHub-Api-Version', '2022-11-28',
      'User-Agent', 'uspire-supabase-timer'
    ),
    body := '{"ref":"main"}'::jsonb,
    timeout_milliseconds := 10000
  );
  select cron.unschedule('uspire-daily-test');
  $$
);

-- Step 2: the real daily timer.
select cron.schedule(
  'uspire-daily-pipeline',
  '0 4 * * *',
  $$
  select net.http_post(
    url := 'https://api.github.com/repos/QuinnDavids/uspire-data-engine/actions/workflows/daily.yml/dispatches',
    headers := jsonb_build_object(
      'Authorization', 'Bearer ' || (select decrypted_secret from vault.decrypted_secrets where name = 'github_dispatch_token'),
      'Accept', 'application/vnd.github+json',
      'X-GitHub-Api-Version', '2022-11-28',
      'User-Agent', 'uspire-supabase-timer'
    ),
    body := '{"ref":"main"}'::jsonb,
    timeout_milliseconds := 10000
  );
  $$
);

-- Checks (run any time):
--   select jobname, schedule, active from cron.job;
--   select status, return_message, start_time from cron.job_run_details order by start_time desc limit 5;
--   select status_code, content, created from net._http_response order by created desc limit 5;   -- 204 = GitHub accepted
