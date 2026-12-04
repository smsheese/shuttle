<script lang="ts">
  import ReloginButton from '$lib/components/ReloginButton.svelte';
  import { untrack } from 'svelte';
  import {
    listConversations,
    mediaSocial,
    openExternal,
    type SocialFacts,
    type SocialOp,
    type SocialReply,
  } from '$lib/api';
  import type { Conversation, Message } from '$lib/types';
  import CommentThread from '$lib/components/CommentThread.svelte';
  import SaveChooser from '$lib/components/SaveChooser.svelte';

  /** Details and actions of a shared Instagram post or reel, drawn beside its picture. */
  let { msg, accountId, conversationId }: { msg: Message; accountId: string; conversationId: string } =
    $props();

  function fact(key: string): string {
    const value = msg.metadata?.[key];
    return typeof value === 'string' ? value.trim() : '';
  }

  const social = $derived((msg.metadata?.social ?? null) as SocialFacts | null);
  const author = $derived(fact('share_author'));
  const url = $derived(fact('share_url'));
  const description = $derived(social?.description || fact('share_caption'));
  const slides = $derived(Number(msg.metadata?.share_slides) || 0);

  let view = $state<'info' | 'share'>('info');
  // The popover open beside its button.
  let pop = $state<{ kind: 'comments' | 'save'; anchor: HTMLElement } | null>(null);
  let busy = $state<string | null>(null);
  let error = $state('');
  let notice = $state('');
  let chats = $state<Conversation[]>([]);
  let filter = $state('');
  let picked = $state<string[]>([]);
  let asked = false;

  const shownChats = $derived(
    chats.filter((c) => c.title.toLowerCase().includes(filter.trim().toLowerCase()))
  );

  async function run(op: SocialOp, label: string = op.kind): Promise<SocialReply | null> {
    if (busy) return null;
    busy = label;
    error = '';
    notice = '';
    try {
      return await mediaSocial(accountId, conversationId, msg.id, op);
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
      return null;
    } finally {
      busy = null;
    }
  }

  // A downloaded post that has no details yet fetches them once; others wait for a click, so
  // scrolling a long chat does not send Instagram a request per post.
  $effect(() => {
    if (asked || social || !msg.metadata?.media_path) return;
    // The download itself reports the details; ask only if none follow, and only once.
    const timer = setTimeout(() => {
      asked = true;
      untrack(() => void run({ kind: 'stats' }));
    }, 1500);
    return () => clearTimeout(timer);
  });

  function togglePop(kind: 'comments' | 'save', event: MouseEvent) {
    pop = pop?.kind === kind ? null : { kind, anchor: event.currentTarget as HTMLElement };
  }

  async function openShare() {
    if (view === 'share') {
      view = 'info';
      return;
    }
    view = 'share';
    picked = [];
    error = '';
    notice = '';
    try {
      chats = await listConversations(accountId, undefined, undefined, false, 0, 50);
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    }
  }

  async function sendShare() {
    const count = picked.length;
    if (!count || !(await run({ kind: 'share', to: [...picked] }))) return;
    view = 'info';
    notice = count === 1 ? 'Sent' : `Sent to ${count} chats`;
  }

  function toggle(id: string) {
    picked = picked.includes(id) ? picked.filter((p) => p !== id) : [...picked, id];
  }

  async function copyLink() {
    try {
      await navigator.clipboard.writeText(url);
      notice = 'Link copied';
    } catch {
      error = 'Could not copy the link';
    }
  }

  function openOnInstagram() {
    if (/^https:\/\/(www\.)?instagram\.com\//.test(url)) void openExternal(url);
  }

  const compact = new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 });
  const count = (n: number | undefined) => (typeof n === 'number' ? compact.format(n) : '—');
  const hint = (name: string, n: number | undefined) =>
    typeof n === 'number'
      ? `${n.toLocaleString()} ${name}`
      : social
        ? `Instagram did not send the number of ${name}`
        : `Load details to see ${name}`;

  function day(iso: string | undefined | null): string {
    if (!iso) return '';
    const date = new Date(iso);
    return Number.isNaN(date.getTime())
      ? ''
      : date.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  }
</script>

<div class="panel">
  <div class="scroll">
    <div class="head">
      <div class="who">
        <span class="author">{author ? `@${author}` : 'Instagram'}</span>
        <span class="sub">
          {[social?.author_name, day(social?.posted_at), slides > 1 ? `1 of ${slides}` : ''].filter(Boolean).join(' · ')}
        </span>
      </div>
      <button
        type="button"
        class="icon"
        disabled={!!busy}
        onclick={() => void run({ kind: 'stats' })}
        title={social ? 'Refresh details' : 'Load details'}
        aria-label={social ? 'Refresh details' : 'Load details'}>⟳</button>
    </div>

    <div class="stats">
      <span class="stat" title={hint('views', social?.views)}>
        <span aria-hidden="true">👁</span><b>{count(social?.views)}</b><small>Views</small>
      </span>
      <button
        type="button"
        class="stat"
        class:on={social?.liked}
        aria-pressed={!!social?.liked}
        disabled={!!busy}
        title={hint('likes', social?.likes)}
        onclick={() => void run({ kind: 'like', on: !social?.liked })}>
        <span aria-hidden="true">{social?.liked ? '♥' : '♡'}</span><b>{count(social?.likes)}</b>
        <small>{social?.liked ? 'Liked' : 'Like'}</small>
      </button>
      <button
        type="button"
        class="stat"
        class:open={pop?.kind === 'comments'}
        aria-expanded={pop?.kind === 'comments'}
        title={hint('comments', social?.comments)}
        onclick={(e) => togglePop('comments', e)}>
        <span aria-hidden="true">💬</span><b>{count(social?.comments)}</b><small>Comment</small>
      </button>
      <button
        type="button"
        class="stat"
        title="{hint('reposts', social?.reposts)}. Reposting opens Instagram."
        onclick={openOnInstagram}>
        <span aria-hidden="true">🔁</span><b>{count(social?.reposts)}</b><small>Repost ↗</small>
      </button>
      <button
        type="button"
        class="stat"
        class:open={view === 'share'}
        aria-expanded={view === 'share'}
        title={hint('shares', social?.shares)}
        onclick={() => void openShare()}>
        <span aria-hidden="true">➤</span><b>{count(social?.shares)}</b><small>Share</small>
      </button>
      <button
        type="button"
        class="stat"
        class:on={social?.saved}
        class:open={pop?.kind === 'save'}
        aria-expanded={pop?.kind === 'save'}
        title={hint('saves', social?.saves)}
        onclick={(e) => togglePop('save', e)}>
        <span aria-hidden="true">🔖</span><b>{count(social?.saves)}</b>
        <small>{social?.saved ? 'Saved' : 'Save'}</small>
      </button>
    </div>
    {#if social?.counts_hidden}
      <p class="line">The author hides public counts, so likes and views may be missing or rough.</p>
    {/if}

    {#if busy}<p class="line" role="status">Working…</p>{/if}
    {#if error}<p class="line bad" role="alert">{error}</p>{/if}
    <ReloginButton {accountId} {error} />
    {#if notice}<p class="line" role="status">{notice}</p>{/if}

    {#if view === 'share'}
      <div class="compose">
        <input
          type="search"
          bind:value={filter}
          placeholder="Search recent chats"
          aria-label="Search recent chats"
          oncontextmenu={(e) => e.stopPropagation()} />
        <button type="button" disabled={!!busy || !picked.length} onclick={() => void sendShare()}>
          Send{picked.length ? ` (${picked.length})` : ''}
        </button>
      </div>
      <ul class="chats">
        {#each shownChats as chat (chat.id)}
          <li>
            <label>
              <input type="checkbox" checked={picked.includes(chat.id)} onchange={() => toggle(chat.id)} />
              <span>{chat.title}</span>
            </label>
          </li>
        {/each}
      </ul>
      <button type="button" class="link" onclick={() => void copyLink()}>Copy link</button>
    {:else}
      {#if social?.title}<p class="title">{social.title}</p>{/if}
      {#if description}<p class="description">{description}</p>{/if}
      <button type="button" class="link" onclick={openOnInstagram}>Open on Instagram ↗</button>
    {/if}
  </div>
</div>

{#if pop?.kind === 'comments'}
  <CommentThread
    anchor={pop.anchor}
    {accountId}
    {conversationId}
    messageId={msg.id}
    total={social?.comments}
    onclose={() => (pop = null)} />
{:else if pop?.kind === 'save'}
  <SaveChooser
    anchor={pop.anchor}
    {accountId}
    {conversationId}
    messageId={msg.id}
    saved={!!social?.saved}
    inCollections={social?.collections ?? []}
    onclose={() => (pop = null)}
    ondone={(text) => {
      pop = null;
      notice = text;
    }} />
{/if}

<style>
  /* The panel takes the picture's height and scrolls inside it; wrapped below, it keeps its own. */
  .panel {
    position: relative;
    flex: 1 1 220px;
    min-width: 0;
    min-height: 312px;
  }
  .scroll {
    position: absolute;
    inset: 0;
    display: flex;
    flex-direction: column;
    gap: 7px;
    overflow-y: auto;
    font-size: 0.88em;
  }
  .head {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 6px;
  }
  .who {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }
  .author {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-weight: 600;
  }
  .sub,
  small {
    font-size: 0.82em;
    opacity: 0.75;
  }
  button {
    border: 0;
    background: none;
    color: inherit;
    font: inherit;
    cursor: pointer;
  }
  button:disabled {
    cursor: default;
    opacity: 0.6;
  }
  .icon {
    padding: 0 4px;
  }
  .stats {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 4px;
  }
  .stat {
    display: flex;
    flex-direction: column;
    align-items: center;
    padding: 4px 2px;
    border-radius: 8px;
    background: color-mix(in srgb, currentColor 9%, transparent);
    line-height: 1.25;
  }
  button.stat:hover:not(:disabled),
  .stat.open {
    background: color-mix(in srgb, currentColor 18%, transparent);
  }
  .stat.on {
    background: color-mix(in srgb, currentColor 24%, transparent);
  }
  p {
    margin: 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  .title {
    font-weight: 600;
  }
  .line {
    font-size: 0.85em;
    opacity: 0.85;
  }
  .bad {
    font-weight: 600;
  }
  .link {
    align-self: flex-start;
    padding: 0;
    font-size: 0.85em;
    text-decoration: underline;
    opacity: 0.85;
  }
  .compose {
    display: flex;
    gap: 4px;
  }
  .compose input {
    flex: 1;
    min-width: 0;
    padding: 4px 7px;
    border: 1px solid color-mix(in srgb, currentColor 30%, transparent);
    border-radius: 6px;
    background: transparent;
    color: inherit;
    font: inherit;
  }
  .compose button {
    flex: none;
    padding: 4px 8px;
    border-radius: 6px;
    background: color-mix(in srgb, currentColor 16%, transparent);
  }
  ul {
    margin: 0;
    padding: 0;
    list-style: none;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .chats label {
    display: flex;
    gap: 6px;
    align-items: center;
    cursor: pointer;
  }
  .chats span {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
</style>
