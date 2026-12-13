// 可灵旧版接口（AK/SK）密钥读取：只从环境变量或 .env 读，代码里不再写死任何密钥。
// 用法：const { AK, SK } = require("./kling_env");
// 查找顺序：进程环境变量 → ENV_FILE 指定的文件 → 仓库根目录 .env
const fs = require("fs");
const path = require("path");

function parseEnvFile(file) {
  const out = {};
  if (!file || !fs.existsSync(file)) return out;
  for (const raw of fs.readFileSync(file, "utf8").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const eq = line.indexOf("=");
    if (eq <= 0) continue;
    const key = line.slice(0, eq).trim();
    let val = line.slice(eq + 1).trim();
    if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
      val = val.slice(1, -1);
    }
    out[key] = val;
  }
  return out;
}

function loadKlingKeys() {
  const fileVars = {
    ...parseEnvFile(path.join(__dirname, ".env")),
    ...parseEnvFile(process.env.ENV_FILE),
  };
  const pick = (name) => (process.env[name] || fileVars[name] || "").trim();
  const AK = pick("KLING_ACCESS_KEY");
  const SK = pick("KLING_SECRET_KEY");
  if (!AK || !SK) {
    throw new Error(
      "缺少可灵密钥：请设置环境变量 KLING_ACCESS_KEY / KLING_SECRET_KEY，" +
        "或写进仓库根目录 .env（也可用 ENV_FILE=/path/to/.env 指定）。",
    );
  }
  return { AK, SK };
}

module.exports = { ...loadKlingKeys(), loadKlingKeys, parseEnvFile };
