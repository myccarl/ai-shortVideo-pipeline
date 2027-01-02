import { createRouter, createWebHashHistory, createWebHistory, type RouteRecordRaw } from "vue-router";
import { DEMO_MODE } from "@/demo/mode";
import { DESKTOP_MODE, fetchDesktopSettings, isReady } from "@/desktop/mode";
import { useAuthStore } from "@/stores/auth";

const routes: RouteRecordRaw[] = [
  {
    path: "/login",
    name: "login",
    component: () => import("@/views/LoginView.vue"),
    meta: { workbench: true, public: true },
  },
  {
    path: "/account",
    name: "account",
    component: () => import("@/views/AccountView.vue"),
    meta: { workbench: true },
  },
  {
    path: "/merchant",
    name: "merchant",
    component: () => import("@/views/MerchantView.vue"),
    props: route => ({ openOrder: typeof route.query.order === "string" ? route.query.order : "" }),
    meta: { workbench: true },
  },
  {
    path: "/admin",
    name: "admin",
    component: () => import("@/views/AdminView.vue"),
    meta: { workbench: true, admin: true },
  },
  {
    path: "/",
    name: "projects",
    component: () => import("@/views/ProjectListView.vue"),
    meta: { workbench: true },
  },
  {
    path: "/projects/new",
    name: "project-new",
    component: () => import("@/views/NewProjectView.vue"),
    meta: { workbench: true },
  },
  {
    // The backend reserves this namespace for immutable, order-bound projects.
    path: "/projects/:id(MC[A-F0-9]{14})/canvas",
    name: "commercial-canvas",
    component: () => import("@/views/CommercialCanvasView.vue"),
    props: true,
    meta: { workbench: true },
  },
  {
    path: "/projects/:id/canvas",
    name: "project-canvas",
    component: () => import("@/views/ProjectCanvasView.vue"),
    props: true,
    meta: { workbench: true },
  },
  {
    path: "/projects/:id",
    name: "workbench",
    component: () => import("@/views/WorkbenchView.vue"),
    props: true,
    meta: { workbench: true },
  },
  {
    path: "/characters",
    name: "characters",
    component: () => import("@/views/CharactersView.vue"),
    meta: { workbench: true },
  },
  {
    path: "/effects",
    name: "effects",
    component: () => import("@/views/EffectsView.vue"),
    meta: { workbench: true },
  },
  {
    path: "/ecom",
    name: "ecom",
    component: () => import("@/views/ecom/EcomJobListView.vue"),
    meta: { workbench: true },
  },
  {
    path: "/ecom/products",
    name: "ecom-products",
    component: () => import("@/views/ecom/EcomProductsView.vue"),
    meta: { workbench: true },
  },
  {
    path: "/ecom/brand",
    name: "ecom-brand",
    component: () => import("@/views/ecom/EcomBrandView.vue"),
    meta: { workbench: true },
  },
  {
    path: "/ecom/new",
    name: "ecom-new",
    component: () => import("@/views/ecom/EcomNewJobView.vue"),
    meta: { workbench: true },
  },
  {
    path: "/ecom/:id",
    name: "ecom-job",
    component: () => import("@/views/ecom/EcomJobView.vue"),
    props: true,
    meta: { workbench: true },
  },
  {
    path: "/tools",
    name: "home",
    component: () => import("@/views/HomeView.vue"),
  },
  {
    path: "/sessions",
    name: "sessions",
    component: () => import("@/views/SessionsView.vue"),
  },
  {
    path: "/canvas/:storyboardId",
    name: "canvas",
    component: () => import("@/views/CanvasView.vue"),
    props: true,
  },
  {
    path: "/clip/:clipId",
    name: "clip-detail",
    component: () => import("@/views/ClipDetailView.vue"),
    props: true,
  },
  {
    path: "/grid/:storyboardId",
    name: "grid",
    component: () => import("@/views/StoryboardGridView.vue"),
    props: true,
  },
];

if (!DEMO_MODE && !DESKTOP_MODE) {
  routes.push(
    { path: "/one-click", name: "one-click", component: () => import("@/views/OneClickView.vue"), meta: { workbench: true } },
    { path: "/one-click/:id", name: "one-click-story", component: () => import("@/views/StoryView.vue"), props: true, meta: { workbench: true } },
  );
}

if (DESKTOP_MODE) {
  const kept = routes.filter((r) => r.path.startsWith("/ecom"));
  routes.splice(0, routes.length, ...kept,
    { path: "/settings", name: "desktop-settings", component: () => import("@/views/DesktopSettingsView.vue"), meta: { workbench: true, public: true } },
    { path: "/:rest(.*)*", redirect: "/ecom" });
}

const router = createRouter({
  // the demo is static files on GitHub Pages: hash URLs need no server-side fallback
  history: DEMO_MODE ? createWebHashHistory(import.meta.env.BASE_URL) : createWebHistory(import.meta.env.BASE_URL),
  routes,
});

// Every page except the sign-in page needs someone signed in (an account, or the shared
// access token / local access, which the server reports as an administrator).
router.beforeEach(async (to) => {
  const auth = useAuthStore();
  if (DESKTOP_MODE) {
    // nobody signs in here; a first start or a new video needs the service keys
    const first = !auth.checked;
    if (first) await auth.load();
    if (to.name !== "ecom-new" && !(first && to.name === "ecom")) return true;
    const settings = await fetchDesktopSettings().catch(() => null);
    if (settings?.keychain_unavailable && to.name === "ecom") return true;
    return !settings || isReady(settings) || { name: "desktop-settings" };
  }
  if (!auth.checked || (!auth.me && !to.meta.public)) await auth.load();
  if (!to.meta.public && !auth.me) return { name: "login", query: { redirect: to.fullPath } };
  if (to.name === "merchant" && !auth.merchantAccess) return { path: "/" };
  // Named navigation can bypass the more specific path matcher.
  if ((to.name === "project-canvas" || to.name === "workbench") && /^MC[A-F0-9]{14}$/.test(String(to.params.id))) {
    return { name: "commercial-canvas", params: { id: to.params.id }, replace: true };
  }
  if (to.name === "commercial-canvas" && !auth.commercialCanvas) return { path: "/" };
  if (to.meta.admin && !auth.me?.is_admin) return { path: "/" };
  if (to.name === "login" && auth.me) return { path: "/" };
  return true;
});

export default router;
