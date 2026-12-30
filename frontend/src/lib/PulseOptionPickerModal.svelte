<script>
  import InfoHint from '$lib/InfoHint.svelte';
  import Select from '$lib/Select.svelte';
  import ModalShell from '$lib/ModalShell.svelte';
  import CardHeader from '$lib/CardHeader.svelte';

  /**
   * Option-chain picker modal extracted from MarketPulse.svelte. All form
   * state stays owned by MarketPulse ($bindable); the async add handlers
   * come in as callbacks. The shared `.search-*` / `.mp-add-*` classes are
   * global rules that remain in MarketPulse.svelte's style block.
   */
  let {
    open = false,
    underlyingName = '',
    hasEquity = false,
    lists = /** @type {any[]} */ ([]),
    targetListId = $bindable(/** @type {any} */ (null)),
    newListName = $bindable(''),
    expiry = $bindable(''),
    side = $bindable(/** @type {'CE'|'PE'} */ ('CE')),
    strike = $bindable(/** @type {number|null} */ (null)),
    expiries = /** @type {string[]} */ ([]),
    strikes = /** @type {number[]} */ ([]),
    onClose,
    onAddOption,
    onAddSpot,
  } = $props();
</script>

<!-- Option-chain picker modal — opens when the operator picks an F&O
     underlying from the Add popup's typeahead. Previously this rendered
     as an inline row below the page chrome which felt jarring; modal
     form keeps the Add flow visually contiguous. Click-overlay / Esc
     to dismiss; targets the watchlist chosen in the Add popup via
     _resolveTargetListId. -->
<ModalShell {open} {onClose} ariaLabel="Pick option strike" zIndex="var(--z-modal-nested)">
    <div class="search-modal" role="presentation" onclick={(e) => e.stopPropagation()}>
      <CardHeader modal title="{underlyingName} — pick contract">
        {#snippet right()}
          <button type="button" class="search-close" title="Close" aria-label="Close" onclick={onClose}>×</button>
        {/snippet}
      </CardHeader>
      <div class="search-body">
        <!-- Watchlist target — same dropdown as the Add popup. Lets the
             operator change target without backing out to the prior
             modal. "+ New watchlist" reveals an inline name input. -->
        <div class="mp-add-section-label">Watchlist</div>
        <div class="search-row">
          <div class="flex-1">
            <Select ariaLabel="Watchlist target" bind:value={targetListId}
              options={[
                ...lists.map(l => ({
                  value: l.id,
                  label: l.is_default ? `${l.name} ★` : l.name,
                })),
                { value: 'NEW', label: '+ New watchlist' },
              ]} />
          </div>
        </div>
        {#if targetListId === 'NEW'}
          <div class="search-row" style="margin-top: 0.4rem;">
            <input bind:value={newListName}
              class="field-input text-[0.7rem] py-1 px-2 flex-1"
              placeholder="New watchlist name" autocomplete="off" />
          </div>
        {/if}

        <div class="mp-add-divider"></div>

        <div class="mp-add-section-label">Option chain</div>
        <div class="search-row" style="flex-wrap: wrap;">
          <!-- Expiry dropdown -->
          <div class="w-28">
            <Select ariaLabel="Expiry" bind:value={expiry}
              options={expiries.map(exp => ({ value: exp, label: exp }))} />
          </div>
          <!-- CE / PE toggle -->
          <span class="flex rounded overflow-hidden border border-[var(--algo-amber-border-soft)]">
            <button type="button"
              onclick={() => side = 'CE'}
              class="text-[0.65rem] font-bold px-2.5 py-0.5 transition-colors
                     {side === 'CE'
                       ? 'bg-[var(--c-action)] text-[var(--navy-ink-deep)]'
                       : 'text-[var(--c-muted)] hover:bg-[var(--algo-amber-bg-soft)]'}">CE</button>
            <button type="button"
              onclick={() => side = 'PE'}
              class="text-[0.65rem] font-bold px-2.5 py-0.5 transition-colors
                     {side === 'PE'
                       ? 'bg-[var(--c-action)] text-[var(--navy-ink-deep)]'
                       : 'text-[var(--c-muted)] hover:bg-[var(--algo-amber-bg-soft)]'}">PE</button>
          </span>
          <!-- Strike dropdown -->
          <div class="w-28">
            <Select ariaLabel="Strike" bind:value={strike}
              disabled={!strikes.length}
              options={strikes.map(k => ({ value: k, label: String(k) }))} />
          </div>
          <button type="button"
            onclick={onAddOption}
            disabled={strike == null || !expiry}
            class="btn-primary text-[0.7rem] py-1 px-3 disabled:opacity-50"
            title="Add this contract to the target watchlist">Add</button>
        </div>

        <div class="mp-add-divider"></div>

        <div class="mp-add-section-label">{hasEquity ? 'Equity (spot)' : 'Spot index'}
          <InfoHint popup text="The contract is added to the watchlist chosen in the previous step." /></div>
        <div class="search-row">
          <button type="button"
            onclick={onAddSpot}
            title={hasEquity ? 'Add the underlying NSE equity' : 'Add the spot index'}
            class="btn-primary text-[0.7rem] py-1 px-3">
            {hasEquity ? `Add ${underlyingName} (NSE)` : 'Add Spot'}
          </button>
        </div>
      </div>
    </div>
</ModalShell>
