import { createApp } from "vue";
import { setupLocale, tx } from "@/i18n";
import ReviewPage from "./ReviewPage.vue";
import "./review.css";

// This entry never starts the workbench router, account store or API client.
const [id, key] = location.hash.slice(1).split(".");
window.addEventListener("hashchange", () => location.reload());
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
void setupLocale().then(() => {
  document.title = tx("样片审看");
  createApp(ReviewPage, { id, inviteKey: key }).mount("#review");
});
