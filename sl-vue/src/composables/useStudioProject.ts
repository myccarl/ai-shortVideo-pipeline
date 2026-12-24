// 工作台与画布共用：按 id 加载项目、订阅 SSE 实时事件，离开页面时断开。
import { tx } from "@/i18n";
import { computed, onMounted, onUnmounted, shallowRef, watch, type Ref } from "vue";
import { useProjectEvents } from "@/composables/useProjectEvents";
import { useWebProjectStore } from "@/stores/webProjectStore";

export function useStudioProject(projectId: Ref<string>, onReset?: () => void) {
  const store = useWebProjectStore();
  const sceneEvent = shallowRef<import("@/types/web").WebProjectEvent>();
  const sseController = shallowRef<ReturnType<typeof useProjectEvents> | null>(null);

  function disconnect(): void {
    if (sseController.value) {
      sseController.value.disconnect();
      sseController.value = null;
    }
  }

  function setupSse(id: string, afterId: number): void {
    disconnect();
    const ctrl = useProjectEvents({
      projectId: id,
      initialLastEventId: afterId,
      onEvent: (ev) => {
        if (ev.type === "scene_order") sceneEvent.value = ev;
        else store.applyEvent(ev);
      },
    });
    sseController.value = ctrl;
    ctrl.connect(afterId);
  }

  async function init(id: string): Promise<void> {
    store.resetCurrentProject();
    onReset?.();
    const detail = await store.loadProject(id);
    if (detail) setupSse(id, store.lastEventId);
  }

  onMounted(() => {
    void store.loadOptions();
    void init(projectId.value);
  });

  watch(projectId, (nextId, prevId) => {
    if (nextId && nextId !== prevId) void init(nextId);
  });

  onUnmounted(disconnect);

  const connectionState = computed(() => sseController.value?.connectionState.value ?? "idle");

  return { store, connectionState, sceneEvent };
}

export const CONNECTION_LABELS: Record<string, string> = {
  idle: tx("未连接"),
  open: tx("已连接"),
  connecting: tx("连接中"),
  reconnecting: tx("重连补发中"),
  closed: tx("已断开"),
};
