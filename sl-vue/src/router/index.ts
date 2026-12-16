import { createRouter, createWebHistory, type RouteRecordRaw } from "vue-router";

const routes: RouteRecordRaw[] = [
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

export default createRouter({
  history: createWebHistory(),
  routes,
});
