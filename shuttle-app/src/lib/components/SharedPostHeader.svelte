<script lang="ts">
  import { openExternal } from '$lib/api';
  import Marquee from '$lib/components/Marquee.svelte';
  import type { Message } from '$lib/types';

  /** Who posted a shared Instagram post, reel or story, with a way to the original. */
  let { msg, caption }: { msg: Message; caption: string } = $props();

  function fact(key: string): string {
    const value = msg.metadata?.[key];
    return typeof value === 'string' ? value.trim() : '';
  }

  const author = $derived(fact('share_author'));
  const kind = $derived(fact('share_kind'));
  const about = $derived(fact('share_caption'));
  const slides = $derived(Number(msg.metadata?.share_slides) || 0);
  const label = $derived(
    kind === 'reel' ? 'Reel' : kind === 'story' ? 'Story' : kind === 'video' ? 'Video' : 'Post'
  );

  function open() {
    const url = fact('share_url');
    if (/^https:\/\/(www\.)?instagram\.com\//.test(url)) void openExternal(url);
  }
</script>

<div class="shared">
  <div class="row">
    <span class="who">{author ? `@${author}` : 'Instagram'}</span>
    <button type="button" class="open" onclick={open} title="Open on Instagram" aria-label="Open {label} on Instagram">
      {label}{slides > 1 ? ` · 1 of ${slides}` : ''} ↗
    </button>
  </div>
  <!-- A story or direct caption already shown under the media is not repeated here. -->
  {#if about && about !== caption}
    <Marquee class="about" text={about} />
  {/if}
</div>

<style>
  .shared {
    display: flex;
    flex-direction: column;
    gap: 1px;
    min-width: 0;
    margin-bottom: 5px;
  }
  .row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    min-width: 0;
  }
  .who {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-weight: 600;
    font-size: 0.9em;
  }
  .open {
    flex: none;
    padding: 0;
    border: 0;
    background: none;
    color: inherit;
    font: inherit;
    font-size: 0.75em;
    opacity: 0.8;
    cursor: pointer;
  }
  .open:hover {
    opacity: 1;
    text-decoration: underline;
  }
  .shared :global(.about) {
    font-size: 0.82em;
    opacity: 0.85;
  }
</style>
