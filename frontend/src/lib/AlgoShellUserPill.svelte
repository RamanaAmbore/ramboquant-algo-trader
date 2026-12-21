<script>
  let { user } = $props();
</script>

<span class="algo-user-pill">
  {user.username ?? ''}
  {#if user.role === 'designated'}
    <span class="algo-user-role algo-user-role-designated" title="designated">DSG</span>
  {:else if user.role === 'admin'}
    <span class="algo-user-role algo-user-role-admin">admin</span>
  {:else if user.role === 'trader'}
    <span class="algo-user-role algo-user-role-trader">trader</span>
  {:else if user.role === 'risk'}
    <span class="algo-user-role algo-user-role-risk">risk</span>
  {:else if user.role === 'partner'}
    <span class="algo-user-role algo-user-role-partner">partner</span>
  {/if}
</span>

<style>
  /* User pill */
  .algo-user-pill {
    display: flex;
    align-items: center;
    gap: 0.3rem;
    font-size: var(--fs-md);
    font-weight: 500;
    color: var(--algo-slate);
    padding: 0.18rem 0.5rem;
    border-radius: 3px;
    background: linear-gradient(180deg, var(--card-stop-hi) 0%, var(--card-stop-mid) 100%);
    border: 1px solid var(--white-10);
    margin-right: 0.25rem;
    white-space: nowrap;
    font-family: var(--font-numeric);
  }


  .algo-user-role {
    font-size: var(--fs-2xs);
    color: var(--c-action);
    font-weight: 700;
    letter-spacing: 0.08em;
    text-transform: uppercase;
  }


  /* Designated tier — violet, matches the DESIGNATED badge in /admin. */
  .algo-user-role.algo-user-role-designated { color: var(--algo-violet); }


  /* Admin tier — amber-400, canonical config/ops colour. */
  .algo-user-role.algo-user-role-admin { color: var(--c-action); }


  /* Trader — green-400 (BUY/long convention, active-trading role). */
  .algo-user-role.algo-user-role-trader { color: var(--c-long); }


  /* Risk — amber-400 at slightly reduced alpha to distinguish from admin
     in dense contexts; same hue signals "caution/oversight" tier. */
  .algo-user-role.algo-user-role-risk { color: rgba(251,191,36,0.75); }


  /* Partner (LP/investor) — muted green to distinguish from full trader. */
  .algo-user-role.algo-user-role-partner { color: rgba(74,222,128,0.6); }
</style>
