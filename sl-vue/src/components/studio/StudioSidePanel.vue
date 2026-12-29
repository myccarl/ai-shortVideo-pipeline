<script setup lang="ts">
import { locale, tx, txServer } from "@/i18n";
// W2 工作台右栏：对话 / 版本历史 / 报告 三个页签 + 底部输入框（说一句话改镜头，花钱前先报价确认）
import { computed, nextTick, ref, watch } from "vue";
import { STATUS_LABELS, type UpdateShotPayload, type WebProjectDetail, type WebProjectStatus } from "@/types/web";
import { QUICK_HINTS, type StudioSelection, type StudioShot } from "./studioTypes";

const props = defineProps<{
  project: WebProjectDetail;
  shots: StudioShot[];
  selected: StudioSelection;
  previewVersion: Record<number, number>;
  submitting: boolean;
}>();

const emit = defineEmits<{
  (e: "select", v: StudioSelection): void;
  (e: "regenerate", index: number, note: string): void;
  (e: "save-shot", index: number, payload: UpdateShotPayload): void;
  (e: "pick-version", index: number, n: number): void;
  (e: "score", score: number): void;
}>();

type Tab = "chat" | "history" | "report";
const tab = ref<Tab>("chat");
const draft = ref("");
const thread = ref<HTMLElement | null>(null);

function formatDuration(seconds: number): string {
  return locale === "ru" ? tx("{0} 秒", [seconds]) : `${seconds}s`;
}

const shot = computed(() => (typeof props.selected === "number" ? props.shots.find((s) => s.index === props.selected) ?? null : null));
const status = computed(() => props.project.status);
const report = computed(() => props.project.final_video?.quality_report ?? null);
const tabs = computed(() => [
  { k: "chat" as Tab, l: tx("对话") },
  { k: "history" as Tab, l: tx("版本历史") },
  ...(report.value || props.project.final_video ? [{ k: "report" as Tab, l: tx("报告") }] : []),
]);

// ── 对话：后端事件 + 本地提示 / 报价卡 ──
interface ChatItem {
  key: string;
  kind: "user" | "bot" | "system" | "media" | "confirm";
  text: string;
  url?: string;
  shotIndex?: number;
  cost?: number;
  ts: number;
  /** 报价卡对应的那条本地用户消息；确认后由后端回显，本地这条删掉避免重复 */
  userKey?: string;
}
const local = ref<ChatItem[]>([]);
let localSeq = 0;

const items = computed<ChatItem[]>(() => {
  const out: ChatItem[] = [];
  let lastStatus = "";
  for (const ev of props.project.events) {
    const p = ev.payload as Record<string, unknown>;
    const ts = Date.parse(ev.created_at) || 0;
    if (ev.type === "user") {
      const text = String(p.text ?? "");
      out.push({ key: `e${ev.id}`, kind: "user", text: p.action ? txServer(text) : text, ts });
    } else if (ev.type === "message") out.push({ key: `e${ev.id}`, kind: "bot", text: txServer(String(p.text ?? "")), ts });
    else if (ev.type === "file" && String(p.kind ?? "") === "video")
      out.push({ key: `e${ev.id}`, kind: "media", text: txServer(String(p.caption || p.title || "")) || tx("视频"), url: String(p.url ?? ""), ts });
    else if (ev.type === "status") {
      const st = String(p.status ?? "");
      if (st && st !== lastStatus) out.push({ key: `e${ev.id}`, kind: "system", text: STATUS_LABELS[st as WebProjectStatus] ?? st, ts });
      lastStatus = st;
    }
  }
  // 本地提示 / 报价卡按发生时间插进后端消息里（稳定排序，同一时刻保持原顺序）
  return [...out, ...local.value].map((m, i) => ({ m, i })).sort((a, b) => a.m.ts - b.m.ts || a.i - b.i).map((x) => x.m);
});

watch(
  () => items.value.length,
  async () => {
    await nextTick();
    thread.value?.scrollTo({ top: thread.value.scrollHeight, behavior: "smooth" });
  },
);

// 后端的长消息（方案全文等）默认折叠
const expanded = ref<Set<string>>(new Set());
const LONG = 140;
function shown(m: ChatItem): string {
  return m.text.length > LONG && !expanded.value.has(m.key) ? `${m.text.slice(0, LONG)}…` : m.text;
}
function toggle(key: string): void {
  const next = new Set(expanded.value);
  if (next.has(key)) next.delete(key);
  else next.add(key);
  expanded.value = next;
}

function say(text: string): void {
  local.value.push({ key: `l${localSeq++}`, kind: "bot", text, ts: Date.now() });
}

// ── 输入框 ──
const target = computed(() => (props.selected === "final" ? null : shot.value));
const placeholder = computed(() => {
  if (status.value === "storyboard_ready") return target.value ? tx("给镜头 {0} 补充画面要求…", [target.value.no]) : tx("先在左边选一个镜头");
  if (status.value === "reviewing") return target.value?.isReviewing ? tx("镜头 {0} 要怎么改？例如：光线暗一点", [target.value.no]) : tx("选中正在审核的镜头来修改");
  if (["generating", "postprod", "scripting"].includes(status.value)) return tx("正在生成，稍等…");
  if (status.value === "planned") return tx("先在中间选一个方案");
  return tx("成片已完成");
});
const canType = computed(() => ["storyboard_ready", "reviewing", "completed"].includes(status.value));

function submit(): void {
  const text = draft.value.trim();
  if (!text) return;
  draft.value = "";
  tab.value = "chat";
  const t = target.value;
  const userKey = `l${localSeq++}`;
  local.value.push({ key: userKey, kind: "user", text: t ? tx("@镜头{0} {1}", [t.no, text]) : text, ts: Date.now() });

  if (status.value === "storyboard_ready") {
    if (!t) return say(tx("先在左边选中一个镜头，我再把这句话补进它的画面描述。"));
    const base = t.raw.kling_prompt || t.raw.image_prompt || t.scene;
    emit("save-shot", t.index, { visual_prompt: `${base}${tx("，")}${text}` });
    return say(tx("已把「{0}」补进镜头 {1} 的画面描述，还没花钱，开始生成时才会用上。", [text, t.no]));
  }
  if (status.value === "reviewing") {
    if (!t) return say(tx("请先选中一个镜头。"));
    if (!t.isReviewing) {
      return say(
        t.status === "locked"
          ? tx("镜头 {0} 已经锁定。这里只能改正在审核的镜头（第 {1} 段）；要单独重拍它，请到顶部「画布」里选中这个镜头。", [t.no, (props.project.current_review_index ?? 0) + 1])
          : tx("镜头 {0} 还没生成，轮到它时再改。", [t.no]),
      );
    }
    local.value.push({ key: `l${localSeq++}`, kind: "confirm", text, shotIndex: t.index, cost: t.raw.estimated_cost_cny, ts: Date.now(), userKey });
    return;
  }
  if (status.value === "completed") {
    say(tx("成片已经完成。要单独重拍某个镜头、换版本后重新合成，请到顶部「画布」里操作；也可以在「报告」里打分。"));
  }
}

function confirm(item: ChatItem): void {
  local.value = local.value.filter((x) => x !== item && x.key !== item.userKey);
  if (item.shotIndex == null) return;
  emit("regenerate", item.shotIndex, item.text);
  say(tx("好的，正在按「{0}」重拍镜头 {1}，旧版本会保留。", [item.text, props.shots.find((s) => s.index === item.shotIndex)?.no]));
}

function cancel(item: ChatItem): void {
  local.value = local.value.filter((x) => x !== item);
  say(tx("已取消，没有花钱。"));
}

function addHint(h: string): void {
  draft.value = draft.value ? `${draft.value.replace(/[，,\s]+$/, "")}${tx("，")}${h}` : h;
}

// ── 报告 ──
const METRIC_LABELS: Record<string, string> = {
  duration_sec: tx("成片时长 (s)"),
  voiceover_sec: tx("配音时长 (s)"),
  av_drift_sec: tx("音画漂移 (s)"),
  loudness_lufs: tx("整体响度 (LUFS)"),
  true_peak_db: tx("真峰值 (dBTP)"),
  caption_count: tx("字幕条数"),
  file_size_mb: tx("文件体积 (MB)"),
  total_clips: tx("总片段数"),
  succeeded_clips: tx("成功片段数"),
  content_quality_score: tx("内容评分"),
  vl_critic_score: tx("视觉评审分"),
  hard_cuts_on_chained_shots: tx("接续镜头硬切数"),
  transition_type: tx("转场效果"),
  bgm_mood: tx("配乐情绪"),
  caption_source: tx("字幕时间来源"),
  video_duration_after_transitions_sec: tx("转场后视频时长 (s)"),
  native_ambience: tx("原生环境声"),
  estimated_cost_cny: tx("预估费用 (¥)"),
};
const VALUE_LABELS: Record<string, string> = {
  tts_timestamps: tx("配音逐字时间戳"),
  whisper: tx("语音识别对齐"), whisper_timestamps: tx("语音识别对齐"),
  char_weighted: tx("按字数估算"), weighted_fallback: tx("按字数估算"),
  fade: tx("叠化"), cut: tx("硬切"),
};

function metricValue(key: string, value: unknown) {
  if (typeof value !== "string") return JSON.stringify(value);
  const transition = key === "transition_type" && /^(\w+) \(([\d.]+)s\)$/.exec(value);
  if (transition) return (VALUE_LABELS[transition[1]] ?? transition[1]) + " · " + tx("{0}s", [transition[2]]);
  return VALUE_LABELS[value] ?? txServer(value);
}
const STRUCTURED = new Set(["clip_providers", "first_frame_candidates", "clip_consistency_scores", "video_candidates"]);
const metrics = computed(() =>
  Object.entries(report.value?.metrics ?? {})
    .filter(([k]) => !STRUCTURED.has(k))
    .map(([k, v]) => ({ k, label: METRIC_LABELS[k] ?? k, value: metricValue(k, v) })),
);
const clipRows = computed(() => {
  const providers = (report.value?.metrics?.clip_providers ?? {}) as Record<string, Record<string, unknown>>;
  return Object.keys(providers)
    .sort((a, b) => Number(a.split("_")[1]) - Number(b.split("_")[1]))
    .map((k) => {
      const v = providers[k] ?? {};
      return { clip: k.replace("clip_", "#"), provider: txServer(String(v.provider ?? "")), duration_sec: Number(v.duration_sec ?? 0), cost_cny: Number(v.cost_cny ?? 0) };
    });
});
const score = ref<number>(props.project.final_video?.final_score ?? 8);
</script>

<template>
  <aside class="border-l border-black/[0.07] flex flex-col min-h-0 bg-white" data-testid="studio-side-panel">
    <div class="h-14 shrink-0 flex items-center gap-1 px-3 border-b border-black/[0.06]">
      <button
        v-for="t in tabs"
        :key="t.k"
        type="button"
        :class="['px-3 py-1.5 rounded-sm text-xs', tab === t.k ? 'bg-neutral-100 font-medium text-neutral-900' : 'text-neutral-500 hover:text-neutral-800']"
        @click="tab = t.k"
      >
        {{ t.l }}
      </button>
    </div>

    <!-- 对话 -->
    <div v-if="tab === 'chat'" ref="thread" class="flex-1 overflow-y-auto px-4 py-4 space-y-3" data-testid="studio-chat">
      <template v-for="m in items" :key="m.key">
        <div v-if="m.kind === 'user'" class="flex justify-end">
          <div class="max-w-[85%] rounded-2xl rounded-br-sm px-3.5 py-2 text-[13px] bg-blue-50">{{ txServer(m.text) }}</div>
        </div>
        <div v-else-if="m.kind === 'system'" class="flex justify-center">
          <span class="px-2.5 py-0.5 rounded-sm bg-neutral-100 text-[11px] text-neutral-500">{{ txServer(m.text) }}</span>
        </div>
        <div v-else-if="m.kind === 'media'" class="rounded-xl border border-neutral-200 p-2 text-xs text-neutral-600">{{ txServer(m.text) }}</div>
        <div v-else-if="m.kind === 'confirm'" class="rounded-xl border border-neutral-200 px-3 py-2.5 shadow-sm" data-testid="confirm-card">
          <div class="text-xs font-medium">{{ tx("重拍镜头 {0}：「{1}」", [shots.find((s) => s.index === m.shotIndex)?.no, m.text]) }}</div>
          <div class="text-[11px] text-neutral-500 mt-0.5">{{ tx("{0} · 约 ¥{1} · 旧版本会保留", [txServer(project.video?.label || "") || tx("当前模型"), (m.cost ?? 0).toFixed(2)]) }}</div>
          <div class="flex gap-2 mt-2">
            <button type="button" :disabled="submitting" class="px-3 py-1 rounded-sm bg-neutral-900 text-white text-xs" @click="confirm(m)">{{ tx("生成") }}</button>
            <button type="button" class="px-2.5 py-1 rounded-sm text-xs hover:bg-neutral-100" @click="cancel(m)">{{ tx("取消") }}</button>
          </div>
        </div>
        <div v-else class="text-[13px] leading-6 text-neutral-800 whitespace-pre-line">
          <span class="text-[11px] mr-1 text-neutral-400">✦</span>{{ shown(m) }}
          <button v-if="m.text.length > LONG" type="button" class="text-[11px] text-blue-700 ml-1" @click="toggle(m.key)">
            {{ expanded.has(m.key) ? tx("收起") : tx("展开") }}
          </button>
        </div>
      </template>
      <div v-if="!items.length" class="text-xs text-neutral-400 text-center py-10">{{ tx("这里会显示生成过程和你的修改意见") }}</div>
    </div>

    <!-- 版本历史 -->
    <div v-else-if="tab === 'history'" class="flex-1 overflow-y-auto px-4 py-4 space-y-3" data-testid="studio-history">
      <template v-if="shot">
        <div class="text-xs text-neutral-500">{{ tx("镜头 {0} · {1} 个版本", [shot.no, shot.versions.length]) }}</div>
        <button
          v-for="v in [...shot.versions].reverse()"
          :key="v.n"
          type="button"
          :class="['w-full text-left rounded-xl border p-3 transition-colors', (previewVersion[shot.index] ?? shot.currentVersion) === v.n ? 'border-blue-700 bg-blue-50/40' : 'border-neutral-200 hover:bg-neutral-50']"
          @click="emit('pick-version', shot.index, v.n)"
        >
          <div class="text-xs flex justify-between">
            <span class="font-medium">v{{ v.n }}</span>
            <span v-if="v.n === shot.currentVersion" class="text-blue-700">{{ shot.status === "locked" ? tx("已锁定") : tx("当前") }}</span>
          </div>
          <div class="text-[12px] text-neutral-700 mt-0.5">{{ tx("「{0}」", [txServer(v.note)]) }}</div>
          <div class="text-[11px] text-neutral-400 mt-0.5">{{ v.createdAt.replace("T", " ") }}<span v-if="v.costCny"> · ¥{{ v.costCny.toFixed(2) }}</span></div>
        </button>
        <div v-if="!shot.versions.length" class="text-xs text-neutral-400">{{ tx("还没有生成过。") }}</div>
        <div v-if="shot.isReviewing" class="pt-2">
          <div class="text-[11px] text-neutral-500 mb-1.5">{{ tx("快速修改（点一下加进输入框）") }}</div>
          <div class="flex flex-wrap gap-1.5">
            <button v-for="h in QUICK_HINTS" :key="h" type="button" class="px-2.5 py-1 rounded-sm border border-neutral-200 text-[11px] hover:bg-neutral-50" @click="addHint(h)">{{ h }}</button>
          </div>
        </div>
      </template>
      <div v-else class="text-xs text-neutral-400">{{ tx("选中一个镜头查看它的版本历史。") }}</div>
    </div>

    <!-- 报告 -->
    <div v-else class="flex-1 overflow-y-auto px-4 py-4 space-y-4" data-testid="studio-report">
      <template v-if="report">
        <div class="flex items-center gap-2 text-xs">
          <span class="font-medium">{{ tx("质量报告") }}</span>
          <span :class="['px-2 py-0.5 rounded-sm', report.warnings.length ? 'bg-amber-50 text-amber-700' : 'bg-emerald-50 text-emerald-700']">
            {{ report.warnings.length ? tx("{0} 项降级", [report.warnings.length]) : tx("无降级项") }}
          </span>
        </div>
        <div class="grid grid-cols-2 gap-1.5">
          <div v-for="m in metrics" :key="m.k" class="rounded-lg bg-neutral-50 px-2.5 py-1.5">
            <div class="text-[10px] text-neutral-500 truncate">{{ m.label }}</div>
            <div class="text-[13px] font-mono font-medium truncate">{{ m.value }}</div>
          </div>
        </div>
        <div v-if="clipRows.length" class="rounded-lg border border-neutral-200 overflow-hidden">
          <table class="w-full text-[11px]">
            <thead class="bg-neutral-50 text-neutral-500"><tr><th class="px-2 py-1 text-left font-normal">{{ tx("镜头") }}</th><th class="px-2 py-1 text-left font-normal">{{ tx("模型") }}</th><th class="px-2 py-1 text-right font-normal">{{ tx("时长") }}</th><th class="px-2 py-1 text-right font-normal">{{ tx("费用") }}</th></tr></thead>
            <tbody>
              <tr v-for="r in clipRows" :key="r.clip" class="border-t border-neutral-100">
                <td class="px-2 py-1 font-mono">{{ r.clip }}</td>
                <td class="px-2 py-1">{{ r.provider }}</td>
                <td class="px-2 py-1 text-right font-mono">{{ formatDuration(r.duration_sec) }}</td>
                <td class="px-2 py-1 text-right font-mono">¥{{ Number(r.cost_cny ?? 0).toFixed(2) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-for="(w, i) in report.warnings" :key="i" class="rounded-lg bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-800">
          <span class="font-mono">{{ w.code }}</span> {{ txServer(w.message) }}
        </div>
      </template>
      <div v-if="project.final_video" class="pt-2 border-t border-neutral-100">
        <div class="text-xs font-medium mb-2">{{ tx("给这条成片打分") }}</div>
        <div class="flex flex-wrap gap-1">
          <button v-for="n in 10" :key="n" type="button" :class="['w-7 h-7 rounded-full text-xs', score === n ? 'bg-neutral-900 text-white' : 'bg-neutral-100 hover:bg-neutral-200']" @click="score = n">{{ n }}</button>
        </div>
        <button type="button" :disabled="submitting" class="mt-2 px-4 py-1.5 rounded-sm bg-neutral-900 text-white text-xs disabled:opacity-50" @click="emit('score', score)">
          {{ project.final_video.final_score ? tx("已评 {0} 分，重新提交", [project.final_video.final_score]) : tx("提交 {0} 分", [score]) }}
        </button>
      </div>
    </div>

    <!-- 输入框 -->
    <form class="m-3 rounded-sm border border-neutral-200 p-2.5 shadow-[0_4px_24px_rgba(0,0,0,0.06)]" data-testid="studio-composer" @submit.prevent="submit">
      <div class="flex gap-1 mb-1">
        <span class="px-2 py-0.5 rounded-sm text-[11px] bg-blue-50 text-blue-700">{{ target ? tx("@镜头{0}", [target.no]) : tx("@整片") }}</span>
      </div>
      <textarea
        v-model="draft"
        rows="2"
        :disabled="!canType"
        :placeholder="placeholder"
        class="w-full resize-none bg-transparent outline-none text-[13px] px-1 placeholder:text-neutral-400 disabled:cursor-not-allowed"
        @keydown.enter.exact.prevent="submit"
      />
      <div class="flex items-center gap-1.5 text-[11px] text-neutral-600">
        <span class="rounded-sm px-2 py-1 bg-neutral-100">{{ txServer(project.video?.label || "") || tx("默认模型") }}</span>
        <span v-if="target" class="rounded-sm px-2 py-1 bg-neutral-100">{{ formatDuration(target.duration) }}</span>
        <button type="submit" :disabled="!canType || !draft.trim()" class="ml-auto w-8 h-8 rounded-sm bg-neutral-900 text-white font-bold disabled:opacity-30">↑</button>
      </div>
    </form>
  </aside>
</template>
