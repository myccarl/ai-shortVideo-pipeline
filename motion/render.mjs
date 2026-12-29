// node render.mjs offer-card renders/card.mp4 [values.json]
import { spawnSync } from "node:child_process";
import { mkdirSync } from "node:fs";
import { dirname } from "node:path";

const [project, out, values] = process.argv.slice(2);
if (!project || !out) {
  console.error("用法：node render.mjs <模板文件夹> <输出.mp4> [文案.json]");
  process.exit(2);
}
mkdirSync(dirname(out), { recursive: true });
const args = ["node_modules/hyperframes/bin/hyperframes.mjs", "render", project, "-o", out, "--fps", "24", "--strict-variables"];
// 容器里内存有限时用 MOTION_WORKERS=1，默认由渲染器按机器决定
if (process.env.MOTION_WORKERS) args.push("--workers", process.env.MOTION_WORKERS);
if (values) args.push("--variables-file", values);
const done = spawnSync(process.execPath, args, {
  stdio: ["ignore", "inherit", "inherit"],
  // 关掉使用数据上报和更新检查，运行中不弹确认
  env: { ...process.env, HYPERFRAMES_NO_TELEMETRY: "1", DO_NOT_TRACK: "1", HYPERFRAMES_NO_UPDATE_CHECK: "1", HYPERFRAMES_AGENT: "1" },
});
process.exit(done.status ?? 1);
