<script lang="ts">
  import ReloginButton from '$lib/components/ReloginButton.svelte';
  import { onMount, tick } from 'svelte';
  import { mediaSocial, type SocialComment, type SocialOp } from '$lib/api';
  import AnchoredPopover from '$lib/components/AnchoredPopover.svelte';

  /** The comments of a shared post as threads: read, page through, and reply in any of them. */
  let {
    anchor,
    accountId,
    conversationId,
    messageId,
    total,
    onclose,
  }: {
    anchor: HTMLElement;
    accountId: string;
    conversationId: string;
    messageId: string;
    total?: number;
    onclose: () => void;
  } = $props();

  interface Thread {
    top: SocialComment;
    replies: SocialComment[];
    /** Replies posted from here, shown even while the thread is folded. */
    mine: SocialComment[];
    open: boolean;
    next: string;
    loading: boolean;
  }

  let threads = $state<Thread[]>([]);
  let next = $state('');
  let loading = $state(false);
  let posting = $state(false);
  let error = $state('');
  let draft = $state('');
  let replyingTo = $state<{ threadId: string; author: string } | null>(null);
  let input = $state<HTMLInputElement>();

  const ask = (op: SocialOp) => mediaSocial(accountId, conversationId, messageId, op);
  const reason = (e: unknown) => (e instanceof Error ? e.message : String(e));
  const unseen = <T extends { id: string }>(have: T[], more: T[]) =>
    more.filter((m) => !have.some((h) => h.id === m.id));

  async function loadComments() {
    if (loading) return;
    loading = true;
    error = '';
    try {
      const reply = await ask({ kind: 'comments', cursor: next || undefined });
      const rows = (reply.comments ?? []).map((top) => ({
        top,
        replies: [],
        mine: [],
        open: false,
        next: '',
        loading: false,
      }));
      threads = [...threads, ...rows.filter((r) => !threads.some((t) => t.top.id === r.top.id))];
      next = reply.next ?? '';
    } catch (e) {
      error = reason(e);
    } finally {
      loading = false;
    }
  }

  async function loadReplies(thread: Thread) {
    if (thread.loading) return;
    thread.open = true;
    thread.loading = true;
    error = '';
    try {
      const reply = await ask({ kind: 'replies', comment_id: thread.top.id, cursor: thread.next || undefined });
      thread.replies = [...thread.replies, ...unseen(thread.replies, reply.comments ?? [])];
      thread.mine = unseen(thread.replies, thread.mine);
      thread.next = reply.next ?? '';
    } catch (e) {
      error = reason(e);
    } finally {
      thread.loading = false;
    }
  }

  function toggle(thread: Thread) {
    if (thread.open) thread.open = false;
    else if (thread.replies.length) thread.open = true;
    else void loadReplies(thread);
  }

  /** Instagram keeps one level of replies: an answer to a reply joins its thread with a mention. */
  async function replyTo(thread: Thread, comment: SocialComment) {
    replyingTo = { threadId: thread.top.id, author: comment.author };
    draft = comment.author ? `@${comment.author} ` : '';
    await tick();
    input?.focus();
  }

  function cancelReply() {
    replyingTo = null;
    draft = '';
  }

  async function post() {
    const text = draft.trim();
    if (!text || posting) return;
    posting = true;
    error = '';
    const target = replyingTo;
    try {
      const reply = await ask({ kind: 'comment', text, reply_to: target?.threadId });
      const posted = reply.posted;
      if (posted) {
        const thread = target && threads.find((t) => t.top.id === target.threadId);
        if (thread) thread.mine = [...thread.mine, posted];
        else threads = [{ top: posted, replies: [], mine: [], open: false, next: '', loading: false }, ...threads];
      }
      cancelReply();
    } catch (e) {
      error = reason(e);
    } finally {
      posting = false;
    }
  }

  function ago(iso: string | null): string {
    if (!iso) return '';
    const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
    if (!Number.isFinite(seconds)) return '';
    if (seconds < 3600) return `${Math.max(1, Math.round(seconds / 60))}m`;
    if (seconds < 86400) return `${Math.round(seconds / 3600)}h`;
    return `${Math.round(seconds / 86400)}d`;
  }

  onMount(() => void loadComments());
</script>

{#snippet comment(thread: Thread, row: SocialComment)}
  <div class="comment">
    <p><b>{row.author}</b> {row.text}</p>
    <span class="meta">
      {ago(row.at)}
      {#if row.likes}· {row.likes} {row.likes === 1 ? 'like' : 'likes'}{/if}
      <button type="button" class="link" onclick={() => void replyTo(thread, row)}>Reply</button>
    </span>
  </div>
{/snippet}

<AnchoredPopover {anchor} title="Comments{total != null ? ` (${total.toLocaleString()})` : ''}" width={360} {onclose}>
  <div class="threads">
    {#each threads as thread (thread.top.id)}
      <div class="thread">
        {@render comment(thread, thread.top)}
        <div class="replies">
          {#if thread.open}
            {#each thread.replies as row (row.id)}
              {@render comment(thread, row)}
            {/each}
          {/if}
          {#each thread.mine as row (row.id)}
            {@render comment(thread, row)}
          {/each}
          {#if thread.loading}
            <span class="meta">Loading…</span>
          {:else if thread.top.replies > 0}
            <span class="meta">
              <button type="button" class="link" onclick={() => toggle(thread)}>
                {thread.open ? 'Hide replies' : `View replies (${thread.top.replies})`}
              </button>
              {#if thread.open && thread.next}
                <button type="button" class="link" onclick={() => void loadReplies(thread)}>More replies</button>
              {/if}
            </span>
          {/if}
        </div>
      </div>
    {:else}
      {#if !loading && !error}<p class="note">No comments to show</p>{/if}
    {/each}
    {#if loading}
      <p class="note">Loading comments…</p>
    {:else if next}
      <button type="button" class="link more" onclick={() => void loadComments()}>Load more comments</button>
    {/if}
  </div>
  {#if error}<p class="note error" role="alert">{error}</p>{/if}
  <ReloginButton {accountId} {error} />
  <form
    onsubmit={(e) => {
      e.preventDefault();
      void post();
    }}>
    {#if replyingTo}
      <span class="meta">
        Replying to @{replyingTo.author}
        <button type="button" class="link" onclick={cancelReply}>Cancel</button>
      </span>
    {/if}
    <div class="row">
      <input
        type="text"
        bind:this={input}
        bind:value={draft}
        maxlength="2200"
        placeholder={replyingTo ? 'Write a public reply…' : 'Add a public comment…'}
        aria-label={replyingTo ? 'Write a public reply' : 'Add a public comment'} />
      <button type="submit" disabled={posting || !draft.trim()}>{posting ? 'Posting…' : 'Post'}</button>
    </div>
  </form>
</AnchoredPopover>

<style>
  .threads {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    padding: 8px 10px;
    display: flex;
    flex-direction: column;
    gap: 10px;
    user-select: text;
  }
  .thread,
  .replies {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .replies {
    margin-left: 10px;
    padding-left: 10px;
    border-left: 2px solid var(--border-subtle);
  }
  .replies:empty {
    display: none;
  }
  p {
    margin: 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  .meta {
    display: flex;
    gap: 8px;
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
  .link {
    padding: 0;
    text-decoration: underline;
  }
  .more {
    align-self: flex-start;
  }
  .note {
    opacity: 0.75;
  }
  .error {
    padding: 0 10px 6px;
    opacity: 1;
    font-weight: 600;
  }
  form {
    display: flex;
    flex-direction: column;
    gap: 4px;
    padding: 8px;
    border-top: 1px solid var(--border-subtle);
  }
  .row {
    display: flex;
    gap: 6px;
  }
  input {
    flex: 1;
    min-width: 0;
    padding: 6px 8px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: transparent;
    color: inherit;
    font: inherit;
  }
  .row button {
    padding: 5px 12px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
  }
  button:disabled {
    cursor: default;
    opacity: 0.6;
  }
</style>
