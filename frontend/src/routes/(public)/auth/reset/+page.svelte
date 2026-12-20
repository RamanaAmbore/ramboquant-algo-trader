<script>
  import PasswordInput from '$lib/PasswordInput.svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { resetPassword } from '$lib/api';

  let token       = $state('');
  let pw          = $state('');
  let confirm     = $state('');
  let loading     = $state(false);
  let error       = $state('');

  $effect(() => {
    token = page.url.searchParams.get('token') || '';
    if (!token) error = 'Reset link is missing the token. Request a new one from the sign-in page.';
  });

  async function submit() {
    error = '';
    if (!token) { error = 'No reset token in URL.'; return; }
    if (pw.length < 8) { error = 'Password must be at least 8 characters.'; return; }
    if (pw !== confirm) { error = 'Passwords do not match.'; return; }
    loading = true;
    try {
      await resetPassword(token, pw);
      goto('/signin?reset=1');
    } catch (e) {
      error = e.message;
    } finally { loading = false; }
  }
</script>

<svelte:head>
  <title>Reset Password | RamboQuant Analytics</title>
  <meta name="description" content="Set a new password on your RamboQuant account." />
  <meta name="robots" content="noindex,nofollow" />
</svelte:head>

<div class="max-w-sm mx-auto mt-4">
  <div class="pub-form-panel">
    <div class="pub-form-panel-header">
      <div class="pub-form-panel-title">Reset Password</div>
    </div>
    <div class="pub-form-panel-body">
      {#if error}
        <div class="pub-banner-error mb-3 p-2 rounded text-xs" role="alert" aria-live="assertive">{error}</div>
      {/if}

      <p class="text-[0.7rem] text-muted mb-3">
        Enter a new password. The reset link is valid for 30 minutes from
        when you requested it.
      </p>

      <div class="space-y-3">
        <div>
          <label class="field-label" for="new-pw">New password</label>
          <PasswordInput id="new-pw" bind:value={pw} placeholder="Min 8 chars, mixed case + digit + symbol" autocomplete="new-password" onenter={submit} />
        </div>
        <div>
          <label class="field-label" for="confirm-pw">Confirm password</label>
          <PasswordInput id="confirm-pw" bind:value={confirm} placeholder="Repeat password" autocomplete="new-password" onenter={submit} />
        </div>
        <button onclick={submit} disabled={loading || !token || !pw || !confirm}
          class="btn-primary w-full disabled:opacity-50 mt-1">
          {loading ? 'Resetting…' : 'Reset password'}
        </button>
      </div>
    </div>
  </div>
</div>

<style>
  /* .signin-panel / .signin-header / .signin-header-title / .signin-body
     retired — chrome promoted to the shared .pub-form-panel family in
     app.css so this page stays consistent with /signin and /contact. */
</style>
