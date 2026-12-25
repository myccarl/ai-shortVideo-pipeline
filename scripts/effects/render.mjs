// The moving previews of the effect templates, drawn locally (no video model, no cost).
//   python scripts/effects/prepare.py <pictures>
//   node scripts/effects/render.mjs <pictures> <out> [id,id]      needs ffmpeg and Chrome (CHROME_PATH)
import { spawn } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join } from "node:path";

const [pics, out, only] = process.argv.slice(2);
const require = createRequire(new URL("../../motion/package.json", import.meta.url));
const { default: puppeteer } = await import(`file://${require.resolve("puppeteer-core").replace(/^(?=\w:)/, "/").replaceAll("\\", "/")}`);
const chrome = process.env.CHROME_PATH || "C:/Program Files/Google/Chrome/Application/chrome.exe";

// template -> pictures; the order is the shader's `fx`
const LOOKS = [
  ["push_in", "su_wan_front", "window"], ["orbit", "chen_xing_side"], ["dolly_zoom", "lin_yue_side", "lake"],
  ["crash_zoom", "ye_cheng_front"], ["crane_up", "terrace"], ["whip_pan", "lin_yue_front", "ye_cheng_side"],
  ["neon", "ye_cheng_side"], ["golden_hour", "su_wan_side"], ["rain_window", "night-phone"], ["first_snow", "lin_yue_side"],
  ["embers", "chen_xing_side"], ["morning_fog", "lake"], ["old_film", "ye_cheng_front"],
  ["burn", "close-up", "lake"], ["ink", "terrace", "su_wan_front"], ["glitch", "chen_xing_front", "ye_cheng_front"],
  ["shatter", "linwan", "window"], ["light_leak", "cup", "lin_yue_front"],
  ["light_sweep", "kettle"], ["spotlight", "cup"], ["splash", "pour"], ["petals", "kettle"], ["cold_mist", "kettle"], ["macro", "cup"],
];
const SEC = 4, FPS = 24, W = 480, H = 640;
mkdirSync(out, { recursive: true });
const shader = readFileSync(new URL("./shader.frag", import.meta.url), "utf8");
const image = (name) => `data:image/png;base64,${readFileSync(join(pics, `${name}.png`)).toString("base64")}`;
const run = (args, input) => new Promise((ok, bad) => {
  const ff = spawn("ffmpeg", ["-v", "error", "-y", ...args], { stdio: [input ? "pipe" : "ignore", "ignore", "inherit"] });
  ff.on("close", (code) => (code ? bad(new Error(`ffmpeg ${code}`)) : ok()));
  if (input) void input(ff.stdin);
});

const browser = await puppeteer.launch({ executablePath: chrome, headless: true, args: ["--ignore-gpu-blocklist", "--allow-file-access-from-files"] });
async function render([id, a, b], fx) {
  const page = await browser.newPage();
  page.on("console", (m) => console.log(id, m.text()));
  await page.setContent(`<canvas width="${W}" height="${H}"></canvas>`);
  await page.evaluate(async (frag, urls, look) => {
    const gl = document.querySelector("canvas").getContext("webgl", { preserveDrawingBuffer: true });
    const make = (type, src) => { const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s); if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s)); return s; };
    const prog = gl.createProgram();
    gl.attachShader(prog, make(gl.VERTEX_SHADER, "attribute vec2 q; varying vec2 uv; void main() { uv = q * .5 + .5; gl_Position = vec4(q, 0., 1.); }"));
    gl.attachShader(prog, make(gl.FRAGMENT_SHADER, frag));
    gl.linkProgram(prog); gl.useProgram(prog);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0); gl.bindAttribLocation(prog, 0, "q"); gl.vertexAttribPointer(gl.getAttribLocation(prog, "q"), 2, gl.FLOAT, false, 0, 0);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
    await Promise.all(urls.map(async (url, i) => {
      const bits = await createImageBitmap(await (await fetch(url)).blob(), { premultiplyAlpha: "none", imageOrientation: "flipY" });
      gl.activeTexture(gl.TEXTURE0 + i); gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, bits);
      for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
      gl.uniform1i(gl.getUniformLocation(prog, "AB"[i]), i);
    }));
    const at = (n) => gl.getUniformLocation(prog, n);
    gl.uniform1i(at("fx"), look);
    window.frames_ = (from, to, total, sec) => { const list = []; for (let i = from; i < to; i++) { gl.uniform1f(at("p"), i / total); gl.uniform1f(at("T"), (i / total) * sec); gl.drawArrays(gl.TRIANGLES, 0, 3); list.push(gl.canvas.toDataURL("image/jpeg", 0.94).slice(23)); } return list; };
  }, shader, [a, b].filter(Boolean).map(image), fx);
  const total = SEC * FPS, frames = [];
  for (let i = 0; i < total; i += 24) frames.push(...await page.evaluate((f, t, n, s) => window.frames_(f, t, n, s), i, i + 24, total, SEC));
  await page.close();
  const bytes = frames.map((f) => Buffer.from(f, "base64"));
  await run(["-f", "image2pipe", "-c:v", "mjpeg", "-r", String(FPS), "-i", "-", "-c:v", "libx264", "-preset", "slow", "-crf", "29", "-pix_fmt", "yuv420p", "-movflags", "+faststart", join(out, `${id}.mp4`)],
    async (stdin) => { for (const f of bytes) if (!stdin.write(f)) await new Promise((r) => stdin.once("drain", r)); stdin.end(); });
  const still = join(out, `${id}.jpg`);
  writeFileSync(still, bytes[Math.round(total * (id === "spotlight" ? 0.55 : id === "light_sweep" ? 0.4 : 0.2))]);
  await run(["-i", still, "-c:v", "libwebp", "-quality", "74", join(out, `${id}.webp`)]);
  console.log("done", id);
}
const todo = LOOKS.map((look, i) => [look, i]).filter(([[id]]) => !only || only.split(",").includes(id));
await Promise.all([0, 1, 2].map(async () => { for (let job; (job = todo.shift());) await render(...job); }));
await browser.close();
