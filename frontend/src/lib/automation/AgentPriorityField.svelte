<script>
  // Run priority (1 runs first, 9 last, 5 default) for one agent row. Saves
  // only `run_priority` on change; anything but a single digit 1-9 is
  // refused and the field snaps back to the stored value.
  import { updateAgent } from '$lib/api';
  import { toast } from '$lib/data/toastStore.svelte.js';

  /** @type {{agent: any, disabled?: boolean, onSaved?: () => any}} */
  let { agent, disabled = false, onSaved } = $props();

  const stored = $derived(agent.run_priority ?? 5);
  let saving = $state(false);

  async function save(/** @type {Event & {currentTarget: HTMLInputElement}} */ e) {
    const input = e.currentTarget;
    const text = input.value.trim();
    if (!/^[1-9]$/.test(text)) {
      toast.error('Priority must be 1 to 9');
      input.value = String(stored);
      return;
    }
    const next = Number(text);
    if (next === stored) return;
    saving = true;
    try {
      await updateAgent(agent.slug, { run_priority: next });
      toast.success(`${agent.name}: priority ${next}`);
      await onSaved?.();
    } catch (err) {
      toast.error(`Priority update failed: ${err?.message || 'unknown error'}`);
      input.value = String(stored);
    } finally {
      saving = false;
    }
  }
</script>

<label class="agent-priority" title="Run order within one pass: 1 runs first, 9 last, 5 is the default">
  <span>Priority</span>
  <input type="number" min="1" max="9" step="1" inputmode="numeric"
    data-testid="agent-priority-input"
    value={stored} disabled={disabled || saving}
    onchange={save} />
</label>

<style>
  .agent-priority {
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    font-size: var(--fs-xs);
    color: var(--c-muted);
  }
  .agent-priority input {
    width: 3.25rem;
    padding: 0 0.25rem;
    font-size: var(--fs-sm);
    font-variant-numeric: tabular-nums;
    color: var(--text-primary);
    background: transparent;
    border: 1px solid var(--slate-10);
    border-radius: 0.25rem;
  }
</style>
