import { onUnmounted } from "vue";
import { useAuthStore } from "@/stores/auth";

// Changing the workbench language reloads the document. Carry the unsaved edit
// across that reload only, never into another workspace or another browser tab.
export function onReload<T>(page: string, snapshot: () => T): T | undefined {
  const me = useAuthStore().me;
  const key = JSON.stringify(["one-click", me?.workspace.id, me?.user_id, page]);
  function remember() {
    try { sessionStorage.setItem(key, JSON.stringify(snapshot())); } catch { /* storage disabled */ }
  }
  window.addEventListener("pagehide", remember);
  onUnmounted(() => window.removeEventListener("pagehide", remember));
  try {
    const raw = sessionStorage.getItem(key);
    sessionStorage.removeItem(key);
    if (raw && performance.getEntriesByType("navigation").some(n => (n as PerformanceNavigationTiming).type === "reload")) {
      return JSON.parse(raw);
    }
  } catch { /* saved versions always load from the workspace */ }
}
