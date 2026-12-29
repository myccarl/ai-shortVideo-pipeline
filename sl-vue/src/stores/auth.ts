import { defineStore } from "pinia";
import { computed, ref } from "vue";
import { DEMO_MODE } from "@/demo/mode";
import { fetchMe, login as apiLogin, logout as apiLogout } from "@/api/accountApi";
import { setWebToken } from "@/api/webApi";
import type { Me, Usage } from "@/types/account";

/** Who is signed in, and this month's usage of their workspace (shown in the header). */
export const useAuthStore = defineStore("auth", () => {
  const me = ref<Me | null>(null);
  const usage = ref<Usage | null>(null);
  const checked = ref(false);
  const merchantAccess = computed(() => !DEMO_MODE && !!me.value?.user_id && !me.value.via_token &&
    !!(me.value.merchant_enabled || me.value.merchant_readonly));

  const commercialCanvas = computed(() => merchantAccess.value && !!me.value?.merchant_enabled &&
    !!me.value.ecom_canvas_enabled);

  /** Returns false when nobody is signed in (the caller shows the sign-in page). */
  async function load(): Promise<boolean> {
    try {
      const data = await fetchMe();
      me.value = data.me;
      usage.value = data.usage;
      return true;
    } catch {
      me.value = null;
      usage.value = null;
      return false;
    } finally {
      checked.value = true;
    }
  }

  async function login(username: string, password: string): Promise<void> {
    const data = await apiLogin(username, password);
    setWebToken(data.token);
    me.value = data.me;
    usage.value = data.usage;
    checked.value = true;
  }

  async function logout(): Promise<void> {
    try {
      await apiLogout();
    } catch {
      // signing out locally is enough when the server is unreachable
    }
    setWebToken("");
    me.value = null;
    usage.value = null;
  }

  return { me, usage, checked, merchantAccess, commercialCanvas, load, login, logout };
});
