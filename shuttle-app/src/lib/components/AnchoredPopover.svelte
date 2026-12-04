<script lang="ts">
  import type { Snippet } from 'svelte';

  /** A small window opened beside the button that launched it; drag its title bar to move it. */
  let {
    anchor,
    title,
    width = 300,
    onclose,
    children,
  }: { anchor: HTMLElement; title: string; width?: number; onclose: () => void; children: Snippet } =
    $props();

  let el = $state<HTMLDivElement>();
  let pos = $state({ left: 0, top: 0 });
  let moved = false;
  let grab: { x: number; y: number } | null = null;

  const clamp = (value: number, size: number, room: number) =>
    Math.max(8, Math.min(value, room - size - 8));

  function place() {
    if (!el) return;
    const box = el.getBoundingClientRect();
    if (moved) {
      pos = { left: clamp(pos.left, box.width, innerWidth), top: clamp(pos.top, box.height, innerHeight) };
      return;
    }
    const at = anchor.getBoundingClientRect();
    const right = at.right + 8;
    const left = right + box.width + 8 <= innerWidth ? right : at.left - box.width - 8;
    pos = { left: clamp(left, box.width, innerWidth), top: clamp(at.top, box.height, innerHeight) };
  }

  /** Rendered under <body>, so the chat's scrolling boxes cannot clip it. */
  function portal(node: HTMLElement) {
    document.body.appendChild(node);
    const observer = new ResizeObserver(() => place());
    observer.observe(node);
    return {
      destroy() {
        observer.disconnect();
        node.remove();
      },
    };
  }

  function startDrag(event: PointerEvent) {
    if (event.button !== 0 || (event.target as HTMLElement).closest('button')) return;
    grab = { x: event.clientX - pos.left, y: event.clientY - pos.top };
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
  }

  function drag(event: PointerEvent) {
    if (!grab || !el) return;
    moved = true;
    const box = el.getBoundingClientRect();
    pos = {
      left: clamp(event.clientX - grab.x, box.width, innerWidth),
      top: clamp(event.clientY - grab.y, box.height, innerHeight),
    };
  }

  $effect(() => {
    function outside(event: PointerEvent) {
      const target = event.target as Node;
      // The launching button toggles the popover itself.
      if (!el?.contains(target) && !anchor.contains(target)) onclose();
    }
    function key(event: KeyboardEvent) {
      if (event.key !== 'Escape') return;
      event.stopPropagation();
      onclose();
    }
    window.addEventListener('pointerdown', outside, true);
    window.addEventListener('keydown', key, true);
    window.addEventListener('resize', place);
    return () => {
      window.removeEventListener('pointerdown', outside, true);
      window.removeEventListener('keydown', key, true);
      window.removeEventListener('resize', place);
    };
  });
</script>

<div
  class="popover"
  role="dialog"
  aria-label={title}
  tabindex="-1"
  bind:this={el}
  use:portal
  style="left: {pos.left}px; top: {pos.top}px; width: {width}px"
  oncontextmenu={(e) => e.stopPropagation()}>
  <header role="presentation" onpointerdown={startDrag} onpointermove={drag} onpointerup={() => (grab = null)}>
    <span>{title}</span>
    <button type="button" onclick={onclose} aria-label="Close">×</button>
  </header>
  {@render children()}
</div>

<style>
  .popover {
    position: fixed;
    z-index: 80;
    display: flex;
    flex-direction: column;
    max-width: calc(100vw - 16px);
    max-height: min(460px, calc(100vh - 16px));
    overflow: hidden;
    background: var(--bg-panel);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    box-shadow: var(--shadow-md);
    font-size: 0.88rem;
  }
  header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    padding: 7px 10px;
    border-bottom: 1px solid var(--border-subtle);
    font-weight: 600;
    cursor: move;
    user-select: none;
    touch-action: none;
  }
  header button {
    border: 0;
    background: none;
    color: inherit;
    font: inherit;
    cursor: pointer;
  }
</style>
