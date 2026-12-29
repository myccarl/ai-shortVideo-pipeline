import { createApp } from "vue";
import ReviewPage from "./ReviewPage.vue";
import "./review.css";

// This entry never starts the workbench router, account store or API client.
const [id, key] = location.hash.slice(1).split(".");
window.addEventListener("hashchange", () => location.reload());
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
createApp(ReviewPage, { id, inviteKey: key }).mount("#review");
