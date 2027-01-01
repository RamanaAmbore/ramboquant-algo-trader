<script>
  // Admin card on /admin/health (issue 137): the market cycle's stages and tasks, and one
  // "reconcile now" action. Reset of a finished task is deliberately not offered here:
  // the server accepts it for send and never-repeat tasks too.
  import { POLL_SLOW_MS } from '$lib/data/cadence.js';
  import { onDestroy } from 'svelte';
  import CardHeader from '$lib/CardHeader.svelte';
  import { fetchMarketCycle, reconcileMarketCycle } from '$lib/api';
  import { visibleInterval } from '$lib/stores';
  import { userRole } from '$lib/rbac';
  import { toast } from '$lib/data/toastStore.svelte.js';
  import { exportRowsToCsv } from '$lib/utils/csvExport';
  import { CSV_COLUMNS, csvRows, fmtTime, matchesTask, stageLabel, statusLabel, taskLabel,
    taskNote } from '$lib/data/marketCycle';

  const POLL_MS = POLL_SLOW_MS;
  const AFTER_RECONCILE_MS = 3000;
  const REFUSED = {
    busy: 'A reconcile pass is already running.',
    starting: 'The market cycle is still starting; try again shortly.',
  };

  let data = $state(/** @type {any} */ (null));
  let error = $state('');
  let asking = $state(false);
  let isFullscreen = $state(false);
  let filter = $state('');
  let _role = $state(/** @type {string} */ ('partner'));
  $effect(() => { _role = $userRole; });
  // the route is admin-only; the health page also admits other roles
  const isAdmin = $derived(_role === 'admin' || _role === 'designated');

  async function load() {
    try {
      data = await fetchMarketCycle();
      error = '';
    } catch (e) {
      error = /** @type {Error} */ (e).message;
    }
  }

  let stopPoll = /** @type {(() => void) | undefined} */ (undefined);
  let refetch = /** @type {ReturnType<typeof setTimeout> | undefined} */ (undefined);
  $effect(() => {
    if (isAdmin && !stopPoll) {
      load();
      stopPoll = visibleInterval(load, POLL_MS);
    }
  });
  onDestroy(() => { stopPoll?.(); clearTimeout(refetch); });

  async function reconcileNow() {
    asking = true;
    try {
      const res = await reconcileMarketCycle();
      if (res?.started) toast.success('Reconcile pass started.');
      else toast.info(REFUSED[res?.reason] ?? 'No reconcile pass was started.');
      clearTimeout(refetch);
      refetch = setTimeout(load, AFTER_RECONCILE_MS);
    } catch (e) {
      toast.error(`Reconcile failed: ${/** @type {Error} */ (e).message}`);
    } finally {
      asking = false;
    }
  }

  const days = $derived((data?.days ?? []).map((/** @type {any} */ day, /** @type {number} */ i) => ({
    date: day.cycle_date,
    current: i === 0,
    empty: day.stages.every((/** @type {any} */ s) => !s.tasks.length),
    stages: day.stages
      .map((/** @type {any} */ s) => ({ ...s,
        shown: s.tasks.filter((/** @type {any} */ t) => matchesTask(t, s.key, filter)) }))
      .filter((/** @type {any} */ s) => !filter.trim() || s.shown.length),
  })));

  /** Failed and missed tasks of a day, for its summary line. */
  const problems = (/** @type {any} */ day) => day.stages.reduce((/** @type {number} */ n, /** @type {any} */ s) =>
    n + (s.counts.failed ?? 0) + (s.counts.missed ?? 0), 0);
</script>

{#if isAdmin}
  <div class="algo-card mc-card" class:fs-card-on={isFullscreen} data-testid="market-cycle-card">
    <CardHeader title="Market cycle" bind:isFullscreen bind:filter cardId="market-cycle"
                label="Market cycle" detectOverflow={false}
                onDownload={() => exportRowsToCsv(csvRows(data), CSV_COLUMNS, 'market-cycle.csv')}
                downloadDisabled={!data} />

    <div class="mc-bar">
      <button type="button" class="mc-btn" data-testid="mc-reconcile" disabled={asking}
              title="Run one ordinary pass now. Finished tasks are never run again."
              onclick={reconcileNow}>{asking ? 'Asking...' : 'Reconcile now'}</button>
      {#if data}<span class="mc-muted">{data.cycle} · as of {fmtTime(data.now, data.days?.[0]?.cycle_date, data.cycle)}</span>{/if}
    </div>

    {#if error}
      <div class="mc-error" role="alert">
        Market cycle unavailable: {error}{data ? ' Showing the last result.' : ''}
      </div>
    {/if}

    {#if !data && !error}
      <div class="mc-muted">Loading...</div>
    {/if}

    <div class="mc-days fs-fill">
    {#each days as day (day.date)}
      <details class="mc-day" open={day.current || !!filter.trim()} data-testid="mc-day">
        <summary>
          {day.current ? 'Current cycle' : 'Previous cycle'} {day.date}
          {#if problems(day)}<span class="mc-problems">{problems(day)} failed or missed</span>{/if}
        </summary>
        {#if day.empty}
          <div class="mc-muted" data-testid="mc-empty">No runs recorded for this cycle yet.</div>
        {:else}
          {#each day.stages as stage (stage.key)}
            <section class="mc-stage" data-testid="mc-stage">
              <h3 class="mc-stage-title">
                {#if stage.trigger_at}<span class="mc-time">{fmtTime(stage.trigger_at, day.date, data.cycle)}</span>{/if}
                {stageLabel(stage.key)}
              </h3>
              {#each stage.shown as task (task.key)}
                {@const note = taskNote(task, day.date, data.cycle)}
                <div class="mc-task mc-s-{task.status}" data-testid="mc-task-{task.key}" data-status={task.status}>
                  <span class="mc-name">{taskLabel(task.key)}</span>
                  <span class="mc-pill">{statusLabel(task.status)}</span>
                  <span class="mc-facts">
                    <span>Last run {fmtTime(task.last_started_at, day.date, data.cycle)}</span>
                    <span>Last success {fmtTime(task.last_success_at, day.date, data.cycle)}</span>
                    <span>Attempts {task.attempts}/{task.max_attempts}</span>
                  </span>
                  {#if note}<span class="mc-note">{note}</span>{/if}
                </div>
              {:else}
                <div class="mc-muted">No runs yet.</div>
              {/each}
            </section>
          {:else}
            <div class="mc-muted">No task matches the search.</div>
          {/each}
        {/if}
      </details>
    {/each}
    </div>
  </div>
{/if}

<style>
  .mc-card { margin-top: 0.6rem; min-width: 0; }
  .mc-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; margin: 0.4rem 0; }
  .mc-days { overflow-y: auto; }
  .mc-btn {
    font-size: var(--fs-md); font-weight: 700; padding: 0.25rem 0.7rem; cursor: pointer;
    color: var(--algo-amber); background: var(--algo-amber-bg);
    border: 1px solid var(--algo-amber-border);
  }
  .mc-btn:disabled { opacity: 0.5; cursor: default; }
  .mc-muted { font-size: var(--fs-md); color: var(--algo-muted); }
  .mc-error { font-size: var(--fs-md); color: var(--algo-red); margin-bottom: 0.4rem; overflow-wrap: anywhere; }
  .mc-day > summary { font-size: var(--fs-lg); font-weight: 700; color: var(--algo-slate); cursor: pointer; padding: 0.3rem 0; }
  .mc-problems { color: var(--algo-red); margin-left: 0.5rem; font-size: var(--fs-md); }
  .mc-stage { margin: 0.4rem 0 0.7rem; }
  .mc-stage-title { font-size: var(--fs-md); font-weight: 700; color: var(--algo-amber); margin: 0 0 0.2rem; }
  .mc-time { font-family: var(--font-numeric); margin-right: 0.35rem; }

  .mc-task {
    --mc-fg: var(--algo-muted); --mc-bg: var(--algo-muted-bg); --mc-line: transparent;
    display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 0.1rem 0.5rem;
    padding: 0.3rem 0.4rem; border-left: 3px solid var(--mc-line);
    border-bottom: 1px solid var(--algo-muted-bg);
  }
  .mc-name { font-size: var(--fs-lg); color: var(--algo-slate); overflow-wrap: anywhere; }
  .mc-pill {
    justify-self: end; align-self: start; font-size: var(--fs-xs); font-weight: 700;
    text-transform: uppercase; letter-spacing: 0.04em; padding: 0.1rem 0.45rem;
    color: var(--mc-fg); background: var(--mc-bg); border: 1px solid var(--mc-fg);
    border-radius: var(--radius-pill);
  }
  .mc-facts, .mc-note { grid-column: 1 / -1; font-size: var(--fs-sm); color: var(--algo-muted); }
  .mc-facts { display: flex; flex-wrap: wrap; gap: 0 0.8rem; font-family: var(--font-numeric); }
  .mc-note { color: var(--mc-fg); overflow-wrap: anywhere; }

  .mc-s-done    { --mc-fg: var(--algo-green); --mc-bg: var(--algo-green-bg); }
  .mc-s-running { --mc-fg: var(--algo-sky); --mc-bg: var(--algo-sky-bg); --mc-line: var(--algo-sky); }
  .mc-s-failed  { --mc-fg: var(--algo-red); --mc-bg: var(--algo-red-bg); --mc-line: var(--algo-red); background: var(--algo-red-bg-soft); }
  .mc-s-missed  { --mc-fg: var(--algo-orange); --mc-bg: transparent; --mc-line: var(--algo-orange); }
  .mc-s-missed .mc-pill { border-style: dashed; }
  .mc-s-waiting { --mc-fg: var(--algo-amber); --mc-bg: var(--algo-amber-bg); --mc-line: var(--algo-amber-border-soft); }
  .mc-s-blocked { --mc-fg: var(--algo-violet); --mc-bg: var(--algo-violet-bg); --mc-line: var(--algo-violet); }
  .mc-s-skipped .mc-name, .mc-s-not_applicable .mc-name { color: var(--algo-muted); }
</style>
