<script>
  // /admin/mcp one-shot request box (POST /api/research/chat): one card with
  // the text entry and Claude's reply. No history in v1: the last reply stays
  // until the next one arrives, and errors keep it on screen. Full screen only
  // toggles a class, so typed text and the reply survive it. The lab-* look
  // comes from the :global rules of the page that mounts this.
  import CardHeader from '$lib/CardHeader.svelte';
  import { postResearchChat } from '$lib/api';
  import { renderMarkdownLite } from '$lib/data/markdownLite.js';

  let chatText    = $state('');
  let chatReply   = $state('');
  let chatError   = $state('');
  let chatInfo    = $state(false);   // 503 = Claude not configured → neutral style
  let chatPending = $state(false);
  let full        = $state(false);

  async function sendChat() {
    const msg = chatText.trim();
    if (!msg || chatPending) return;
    chatPending = true;
    chatError = '';
    chatInfo = false;
    try {
      const res = await postResearchChat(msg);
      chatReply = res?.reply ?? '';
    } catch (/** @type {any} */ e) {
      if (e?.name === 'AbortError') {
        chatError = 'Timed out waiting for Claude.';
      } else {
        chatError = e?.detail || e?.message || 'Request failed.';
      }
      chatInfo = e?.status === 503;
    } finally {
      chatPending = false;
    }
  }

  function downloadReply() {
    const url = URL.createObjectURL(new Blob([chatReply], { type: 'text/markdown' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = 'mcp-reply.md';
    a.click();
    URL.revokeObjectURL(url);
  }
</script>

<section class="lab-card lab-chat" class:fs-card-on={full} class:has-reply={!!chatReply}
         aria-label="MCP chat">
  <CardHeader title="Ask Claude" label="Ask Claude" bind:isFullscreen={full}
              showSearch={false} detectOverflow={false}
              onDownload={chatReply ? downloadReply : null}
              downloadDisabled={!chatReply}
              downloadTitle="Download the reply as Markdown" />
  <textarea class="lab-chat-input"
            bind:value={chatText}
            maxlength="4000"
            rows="3"
            aria-label="Message"
            placeholder="Ask about positions, orders, or research. Read-only: order actions need a confirm token minted below."
            disabled={chatPending}></textarea>
  <div class="lab-chat-actions">
    <button class="copy-btn lab-chat-send" type="button"
            onclick={sendChat}
            disabled={chatPending || chatText.trim() === ''}>Send</button>
    {#if chatPending}
      <span class="lab-chat-thinking">Thinking…</span>
    {/if}
  </div>
  {#if chatError}
    <div class="lab-chat-msg" class:lab-chat-info={chatInfo} class:lab-chat-error={!chatInfo} role="alert">{chatError}</div>
  {/if}
  {#if chatReply}
    <!-- claude -p replies come back as markdown prose (bold, bullets,
         headers) — renderMarkdownLite escapes the raw text FIRST, then
         layers markdown syntax on top, so {@html} here can never render
         a literal tag from the reply as a real element. -->
    <div class="lab-chat-reply">{@html renderMarkdownLite(chatReply)}</div>
  {/if}
</section>

<style>
  /* The shared card background, identical in normal and full screen (it is
     opaque, so the page does not show through). */
  .lab-card { display: flex; flex-direction: column; gap: 0.5rem; margin-top: 0.6rem;
              background: var(--card-bg-gradient); }
  .lab-card.fs-card-on .lab-chat-input { flex: 1 1 auto; resize: none; }
  .lab-card .lab-chat-reply { min-height: 45dvh; max-height: 70dvh; }
  .lab-card.fs-card-on .lab-chat-reply { max-height: none; flex: 1 0 auto; }
  /* With a reply on a full-screen card the entry gives the room to the reply. */
  .lab-card.fs-card-on.has-reply .lab-chat-input { flex: 0 0 auto; }

  @media (pointer: coarse) {
    /* 16px: below that iOS zooms on focus and can push the box off screen. */
    .lab-card .lab-chat-input { font-size: calc(var(--fs-base) * 8 / 7); }
    /* The on-screen keyboard overlays a fixed full-screen card (iOS does not
       shrink dvh for it), so Send sits above the box and the box stays in the
       upper part of the screen. */
    .lab-card.fs-card-on .lab-chat-input {
      flex: 0 0 auto;
      /* Ends at mid-screen: page chrome above the card, then 5.5rem of card
         padding, header and Send row. */
      height: calc(50dvh - var(--fs-card-top, 6.3rem) - 5.5rem);
    }
    .lab-card.fs-card-on.has-reply .lab-chat-input { height: 6rem; }
    .lab-card.fs-card-on .lab-chat-actions { order: -1; }
    .lab-card.fs-card-on :global(.card-header) { order: -2; }
  }
</style>
