<!-- Release / Cancel for one HELD order, shown on its order card and in the card window. -->
<script>
  import { releaseHeldOrder, cancelHeldOrder } from '$lib/api';
  import { toast } from '$lib/data/toastStore.svelte.js';
  import { ordersStore } from '$lib/data/marketDataStores.svelte.js';
  import { heldRowId, notifyHeldChanged } from '$lib/data/heldRows.js';
  import ConfirmModal from '$lib/ConfirmModal.svelte';

  /** @type {{ order: any, onDone?: () => void }} */
  const { order, onDone = undefined } = $props();

  let confirmRef = $state(null);
  let busy = $state(false);

  const label = () =>
    `${order.transaction_type} ${order.quantity} ${order.tradingsymbol || order.symbol} (${order.account})`;

  async function run(/** @type {'release'|'cancel'} */ kind) {
    const id = heldRowId(order);
    if (!id || busy) return;
    const release = kind === 'release';
    const text = label();
    const ok = await confirmRef?.ask({
      title: release ? 'Release held order?' : 'Cancel held order?',
      message: release
        ? `${text} will be sent to the broker now.`
        : `${text} will be cancelled, not sent to the broker.`,
      danger: true,
      confirmLabel: release ? 'Release' : 'Cancel order',
      cancelLabel: 'Keep held',
    });
    if (!ok) return;
    busy = true;
    try {
      await (release ? releaseHeldOrder : cancelHeldOrder)(id);
      toast.success(`${release ? 'Released' : 'Cancelled'} ${text}`);
      onDone?.();
    } catch (e) {
      toast.error(/** @type {any} */ (e)?.message || `${release ? 'Release' : 'Cancel'} refused`);
    } finally {
      busy = false;
      // Also after a refusal: the backend may have settled the row (position already flat).
      notifyHeldChanged();
      ordersStore.load({ force: true });
    }
  }

  // Keep clicks and Enter/Space away from the card's own open-window handler.
  const stopKeys = (/** @type {KeyboardEvent} */ e) => {
    if (e.key === 'Enter' || e.key === ' ') e.stopPropagation();
  };
</script>

<div class="held-actions" role="presentation" onclick={(e) => e.stopPropagation()} onkeydown={stopKeys}>
  <button type="button" class="held-act held-act-release" disabled={busy} onclick={() => run('release')}>Release</button>
  <button type="button" class="held-act held-act-cancel" disabled={busy} onclick={() => run('cancel')}>Cancel</button>
  <ConfirmModal bind:this={confirmRef} zIndex="var(--z-confirm-over-drawer)" />
</div>

<style>
  .held-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 6px; }
  .held-act {
    min-height: 1.75rem;
    padding: 2px 14px;
    background: transparent;
    border-radius: var(--btn-radius);
    font-size: var(--fs-sm);
    font-weight: 700;
    cursor: pointer;
  }
  .held-act:disabled { opacity: var(--btn-disabled-opacity); cursor: default; }
  .held-act-release { border: 1px solid var(--btn-amber-border); color: var(--btn-amber); }
  .held-act-release:hover:not(:disabled) { background: var(--btn-amber-bg-hi); }
  .held-act-cancel { border: 1px solid var(--btn-sell-border); color: var(--btn-sell); }
  .held-act-cancel:hover:not(:disabled) { background: var(--btn-sell-bg-hi); }
</style>
