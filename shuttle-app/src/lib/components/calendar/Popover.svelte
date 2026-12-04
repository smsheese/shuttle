<script lang="ts">
  import type { Snippet } from 'svelte';

  /**
   * A panel that hangs from the element that opened it. Closes on an outside press or Escape.
   * Rendered into <body> so no overflow or transform ancestor can clip it.
   */
  interface Props {
    anchor: HTMLElement;
    label: string;
    width?: number;
    /** A form: a press outside must not throw away what was typed. */
    sticky?: boolean;
    onclose: () => void;
    children: Snippet;
  }

  let { anchor, label, width = 320, sticky = false, onclose, children }: Props = $props();

  let root = $state<HTMLDivElement | null>(null);
  let height = $state(0);
  let pos = $state({ top: 8, left: 8 });

  function place() {
    const rect = anchor.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const w = Math.min(width, vw - 16);
    const left = Math.min(Math.max(8, rect.left), Math.max(8, vw - w - 8));
    let top = rect.bottom + 6;
    if (top + height > vh - 8) {
      top = rect.top - height - 6 >= 8 ? rect.top - height - 6 : Math.max(8, vh - height - 8);
    }
    pos = { top, left };
  }

  $effect(() => {
    void height;
    place();
  });

  $effect(() => {
    function onPointerDown(e: PointerEvent) {
      const t = e.target as Node;
      if (!sticky && !root?.contains(t) && !anchor.contains(t)) onclose();
    }
    function onKey(e: KeyboardEvent) {
      if (e.key !== 'Escape') return;
      e.preventDefault();
      e.stopPropagation();
      onclose();
    }
    window.addEventListener('pointerdown', onPointerDown, true);
    window.addEventListener('keydown', onKey, true);
    window.addEventListener('resize', place);
    return () => {
      window.removeEventListener('pointerdown', onPointerDown, true);
      window.removeEventListener('keydown', onKey, true);
      window.removeEventListener('resize', place);
    };
  });

  function toBody(node: HTMLElement) {
    document.body.appendChild(node);
    node.focus();
    return { destroy: () => node.remove() };
  }
</script>

<div
  class="calendar-popover"
  use:toBody
  bind:this={root}
  bind:offsetHeight={height}
  role="dialog"
  aria-label={label}
  tabindex="-1"
  style="top:{pos.top}px;left:{pos.left}px;width:min({width}px, calc(100vw - 16px))"
>
  {@render children()}
</div>

<style>
  .calendar-popover {
    position: fixed;
    z-index: 220;
    box-sizing: border-box;
    max-height: calc(100vh - 16px);
    overflow-y: auto;
    padding: 14px;
    display: flex;
    flex-direction: column;
    gap: 10px;
    background: var(--bg-panel);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    box-shadow: 0 16px 48px rgba(0, 0, 0, 0.28);
    font-size: 13px;
    outline: none;
  }
</style>
