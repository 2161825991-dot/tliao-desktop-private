const blockedInspectorKeys = new Set(["i", "j", "c"]);

function stopEvent(event: Event) {
  event.preventDefault();
  event.stopPropagation();
  event.stopImmediatePropagation();
}

function isBlockedDebugShortcut(event: KeyboardEvent) {
  const key = event.key.toLowerCase();
  if (event.key === "F12") return true;
  if ((event.metaKey || event.ctrlKey) && key === "u") return true;
  if (event.metaKey && event.altKey && blockedInspectorKeys.has(key)) return true;
  return event.ctrlKey && event.shiftKey && blockedInspectorKeys.has(key);
}

/**
 * These guards remove ordinary source-inspection entry points from production.
 * They are intentionally disabled for local development; release Web Inspector
 * is independently disabled in tauri.conf.json and omitted from Rust features.
 */
export function installProductionUiGuards() {
  if (!import.meta.env.PROD) return;

  document.addEventListener("contextmenu", stopEvent, { capture: true });
  document.addEventListener(
    "keydown",
    (event) => {
      if (isBlockedDebugShortcut(event)) stopEvent(event);
    },
    { capture: true },
  );
}

