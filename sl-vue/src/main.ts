import { setupLocale, tx } from "./i18n";
import "./style/main.css";

// 先定语言再加载页面代码：页面里有些常量在加载时就取了译文
async function start(): Promise<void> {
  await setupLocale();
  document.title = tx("AI 短视频工作台");
  const [{ createApp }, { createPinia }, { default: App }, { default: router }] = await Promise.all([
    import("vue"), import("pinia"), import("./App.vue"), import("./router"),
  ]);
  createApp(App).use(createPinia()).use(router).mount("#app");
}
void start();
