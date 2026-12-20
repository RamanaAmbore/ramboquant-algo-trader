<script>
  import PasswordInput from '$lib/PasswordInput.svelte';
  import { onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import { changePassword } from '$lib/api';
  import { authStore } from '$lib/stores';

  let pw         = $state('');
  let confirm    = $state('');
  let loading    = $state(false);
  let error      = $state('');

  // Belt-and-braces: if there's no JWT in sessionStorage we can't even
  // call the endpoint. Bounce to /signin in that case.
  onMount(() => {
    if (!$authStore.user || !$authStore.token) {
      goto('/signin');
    }
  });

  async function submit() {
    error = '';
    if (pw.length < 8)   { error = 'Password must be at least 8 characters.'; return; }
    if (pw !== confirm)  { error = 'Passwords do not match.'; return; }
    loading = true;
    try {
      const data = await changePassword(pw);
      // Backend bumps token_version so the JWT we used to call this
      // endpoint is now invalid. Replace it with the fresh one before
      // navigating anywhere else.
      authStore.login(data.access_token, {
        username:     data.username,
        role:         data.role,
        display_name: data.display_name,
      });
      // Route post-change based on tier: firm owner + operational tier
      // land on the algo dashboard; trader gets dashboard too; everyone
      // else (partner / LP) lands on /performance.
      const isAdminTier = data.role === 'designated'
                       || data.role === 'admin'
                       || data.role === 'trader'
                       || data.role === 'risk';
      goto(isAdminTier ? '/dashboard' : '/performance');
    } catch (e) {
      error = e.message;
    } finally { loading = false; }
  }
</script>

<svelte:head>
  <title>Change Password | RamboQuant Analytics</title>
  <meta name="description" content="Set a new password on your RamboQuant account." />
  <meta name="robots" content="noindex,nofollow" />
</svelte:head>

<div class="max-w-sm mx-auto mt-4">
  <div class="pub-form-panel">
    <div class="pub-form-panel-header">
      <div class="pub-form-panel-title">Set New Password</div>
    </div>
    <div class="pub-form-panel-body">
      {#if error}
        <div class="pub-banner-error mb-3 p-2 rounded text-xs">{error}</div>
      {/if}

      <p class="text-[0.7rem] text-muted mb-3">
        An admin reset your password. Set a new one of your own before
        you can use the platform.
      </p>

      <div class="space-y-3">
        <div>
          <label class="field-label" for="cp-new">New password</label>
          <PasswordInput id="cp-new" bind:value={pw} placeholder="Min 8 chars, mixed case + digit + symbol" autocomplete="new-password" onenter={submit} />
        </div>
        <div>
          <label class="field-label" for="cp-confirm">Confirm password</label>
          <PasswordInput id="cp-confirm" bind:value={confirm} placeholder="Repeat password" autocomplete="new-password" onenter={submit} />
        </div>
        <button onclick={submit} disabled={loading || !pw || !confirm}
          class="btn-primary w-full disabled:opacity-50 mt-1">
          {loading ? 'Setting…' : 'Set password'}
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
