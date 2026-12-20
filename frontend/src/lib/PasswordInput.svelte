<script>
  // Password field with the Show / Hide text toggle overlaid on the right
  // edge. Single source for /signin, /auth/reset and /auth/change-password.
  // Renders the same `.field-input` the surrounding form uses (global class).
  let {
    id,
    value = $bindable(''),
    placeholder = '',
    autocomplete = /** @type {any} */ ('new-password'),
    required = false,
    onenter = undefined,
  } = $props();

  let shown = $state(false);
</script>

<div class="pw-wrap">
  <input {id} type={shown ? 'text' : 'password'} bind:value
    class="field-input pw-input" {placeholder} {autocomplete}
    required={required || undefined} aria-required={required ? 'true' : undefined}
    onkeydown={onenter ? (e) => e.key === 'Enter' && onenter() : undefined} />
  <button type="button" class="pw-toggle" tabindex="-1"
    onclick={() => shown = !shown}>{shown ? 'Hide' : 'Show'}</button>
</div>

<style>
  /* Small text button overlaid on the right edge of the input; neutral with
     the cream palette (muted text, darker on hover), no icon. */
  .pw-wrap { position: relative; }
  .pw-input { padding-right: 3.2rem; }   /* room for the Show / Hide button */
  .pw-toggle {
    position: absolute; right: 0.5rem; top: 50%; transform: translateY(-50%);
    font-size: var(--fs-md); font-weight: 600; letter-spacing: 0.03em;
    /* AA-contrast muted colour (the previous grey measured 4.39:1). */
    color: var(--cream-field-muted); background: transparent; border: none; cursor: pointer;
    padding: 0.15rem 0.35rem;
  }
  .pw-toggle:hover { color: var(--cream-field-ink); }
</style>
