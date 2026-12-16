# sl-vue · 短视频网页工作台

Vue 3 + Vite + Pinia + Tailwind + Vue Flow 单页应用，对接 Python 后端 `main_v2` 的网页工作台接口（`/api/v1/web/*`）和分镜接口（`storyboard_api`）。

## 启动

```bash
cd sl-vue
cp .env.example .env   # 默认 VITE_USE_MOCK=false
npm install
npm run dev
# http://localhost:5173
```

后端默认走 Vite proxy 到 `http://localhost:8000`；设置 `VITE_BACKEND_BASE` 可指向其他 API。

本机零成本联调：后端用 `WEB_FAKE_PIPELINE=1 uvicorn main_v2:app --port 8000` 启动，LLM / 视频 / TTS 都换成本地模拟（严禁在生产环境开启）。完整步骤见仓库根目录 README「本机启动 Web 工作台」。

登录：成员用管理员开通的账号密码登录（`/login`），登录后的会话令牌存在浏览器 localStorage。管理员也可以在登录页用 `WEB_ACCESS_TOKEN` 进入。本机访问且后端没设 `WEB_ACCESS_TOKEN` 时免登录（以管理员身份）。`VITE_WEB_ACCESS_TOKEN` 只用于本机开发，不要写进生产构建。

## 页面

| 路由 | 页面 |
|---|---|
| `/login` | 登录 |
| `/account` | 我的账号：本月用量与明细、修改密码 |
| `/admin` | 客户管理（仅管理员）：客户工作区、每月额度、账号开通 / 停用 / 重置密码 |
| `/` | 视频创作项目列表 |
| `/projects/new` | 新建项目 |
| `/projects/:id` | 项目工作台：选方案、编辑分镜、逐段生成与审核、成片播放下载与打分 |
| `/characters` | 角色库：新建 / 编辑 / 复制 / 删除角色，参考图与多视角生成，真人授权 |
| `/ecom` | 带货视频列表（含命令行做的任务，只读） |
| `/ecom/new` | 新建带货视频：商品图（或从商品库选）、卖点、价格、视频模型、预算、品牌包 |
| `/ecom/products` | 商品库：存商品图和卖点，做视频时直接选 |
| `/ecom/brand` | 品牌包：logo、品牌色、片尾，成片自动套用 |
| `/ecom/:id` | 带货视频详情：进度、播放下载（带品牌 / 原片）、费用明细、提示、续跑、换品牌包、存入商品库 |
| `/tools` | 画布入口（输入 plan_id 打开分镜画布） |
| `/canvas/:storyboardId` | 分镜画布 |
| `/grid/:storyboardId` | 分镜网格视图 |
| `/clip/:clipId` | 单个片段详情 |
| `/sessions` | 会话历史 |

## 目录

- `src/api/`：接口封装（`webApi.ts` 工作台、`ecomApi.ts` 带货视频、`client.ts` axios 实例）
- `src/views/`：页面，`src/views/ecom/` 为带货视频
- `src/stores/`：Pinia store
- `src/types/`：接口类型
- `src/__tests__/`：vitest 测试

## 检查

```bash
npm run type-check
npm test
npm run build
```

CI（`.github/workflows/tests.yml`）在每个 PR 上跑 `type-check` 和 `npm test`。
