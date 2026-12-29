<script setup lang="ts">
import { tx } from "@/i18n";
import LocaleSwitch from "@/components/layout/LocaleSwitch.vue";
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { categories, randomKey, reviewDate, reviewLabels, stamp, when, type Note } from "./notes";

import FinalDecision from "./FinalDecision.vue";
import type { Packet } from "@/api/delivery";
const labels = reviewLabels();
type Previous = { version: number; duration_ms: number; comments: (Note & { result?: string; new_ms?: number; status: keyof typeof labels })[] };
type Film = { package?: Packet; covers: Record<string,string>; previous?: Previous; confirmed_at?: string | null; shop: string; product: string; version: number; expires_at: string; duration_ms: number;
  has_cover: boolean; message: string; submitted: boolean };
type Draft = { notes: Note[]; editing: number | null; item: Note; pending: string };
const props = defineProps<{ id: string; inviteKey?: string }>();
const base = "/api/v1/review/" + encodeURIComponent(props.id);
const film = ref<Film>();
const old = ref(false);
const confirming = ref(false);
const showing = computed(() => old.value ? film.value?.previous : film.value);
const player = ref<HTMLVideoElement>();
const form = ref<HTMLFormElement>();
const busy = ref(false);
const error = ref("");
const mediaFailed = ref(false);
const time = ref(0);
const receipt = ref("");
const enter = ref(!!props.inviteKey);
const storage = "review:" + props.id;
const empty = (): Note => ({ category: "画面", text: "", start_ms: null, end_ms: null });
const draft = ref<Draft>({ notes: [], editing: null, item: empty(), pending: "" });
const item = computed(() => draft.value.item);
const last = computed(() => (showing.value?.duration_ms || 1) - 1);
const valid = computed(() => {
  const { start_ms: a, end_ms: b, text } = item.value;
  return text.trim() && (a === null || (a >= 0 && a <= last.value && (b === null || (b > a && b <= last.value+1))));
});
const locked = computed(() => busy.value || (!film.value?.submitted && !!draft.value.pending));
const offline = ref(false);
function persist() {
  if (!film.value || film.value.submitted) return;
  try { sessionStorage.setItem(storage, JSON.stringify(draft.value)); }
  catch { offline.value = true; }
}
watch(draft, persist, { deep: true });
function clearSaved() {
  try { sessionStorage.removeItem(storage); } catch { /* private browsing */ }
}
function unavailable() {
  film.value = undefined;
  error.value = tx("暂时无法审片。请重新打开原邀请，或联系制作人核对有效期和权限。");
}
async function load() {
  if (!/^[0-9a-f]{32}$/.test(props.id)) return unavailable();
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    const open = enter.value && props.inviteKey;
    const res = await fetch(base + (open ? "/open" : ""), open ? {
      method: "POST", headers: { "X-Review": "1", "X-Review-Invite": open },
    } : {});
    if ([401, 403, 404].includes(res.status)) return unavailable();
    if (!res.ok) throw Error();
    const info: Film = await res.json();
    if (open) {
      history.replaceState(null, "", "#" + props.id);
      enter.value = false;
    }
    film.value = info;
    if (info.submitted) clearSaved();
    else {
      try {
        const saved = sessionStorage.getItem(storage);
        if (saved) draft.value = JSON.parse(saved);
      } catch { offline.value = true; }
    }
  } catch { error.value = tx("没有连上审片服务，请重试。"); }
  finally { busy.value = false; }
}
onMounted(() => { if (!enter.value) void load(); });
function approved(packet: Packet) {
  film.value!.package = packet;
  film.value!.submitted = true;
  clearSaved();
}
function sync() {
  if (player.value) time.value = Math.min(last.value, Math.round(player.value.currentTime * 1000));
}
function seek(ms: number | null, previous = false) {
  if (!player.value) return;
  player.value.pause();
  if (ms === null && player.value.readyState >= 1) sync();
  const switching = old.value !== previous;
  old.value = previous;
  confirming.value = false;
  time.value = Math.min(last.value, ms ?? time.value);
  if (switching) mediaFailed.value = false;
  else player.value.currentTime = time.value / 1000;
  if (ms !== null) player.value.scrollIntoView({ block: "nearest" });
}
function loaded() {
  if (player.value && time.value) player.value.currentTime = time.value / 1000;
}
async function edit(index: number, whole = false) {
  player.value?.pause();
  sync();
  confirming.value = false;
  draft.value.editing = index;
  draft.value.item = index < 0 ? { ...empty(), start_ms: whole ? null : time.value } : { ...draft.value.notes[index] };
  error.value = "";
  await nextTick();
  form.value?.scrollIntoView({ block: "nearest" });
}
function saveNote() {
  if (!valid.value) return;
  const d = draft.value;
  if (d.editing === -1) d.notes.push({ ...d.item });
  else if (d.editing !== null) d.notes[d.editing] = { ...d.item };
  d.editing = null;
}
function setTime(key: "start_ms" | "end_ms", e: Event) {
  const field = e.target as HTMLInputElement;
  if (!field.value && key === "start_ms") {
    field.value = String(item.value.start_ms! / 1000);
    return;
  }
  item.value[key] = field.value ? Math.round(field.valueAsNumber * 1000) : null;
}
async function submit(confirm = false) {
  const d = draft.value;
  const video = film.value;
  if (busy.value || old.value || !video || d.editing !== null) return;
  if (confirm ? !video.previous || d.notes.length : !d.notes.length) return;
  busy.value = true;
  error.value = "";
  d.pending ||= randomKey();
  persist();
  try {
    const body = confirm ? { version: video.version, previous_version: video.previous!.version } : { comments: d.notes };
    const res = await fetch(base + (confirm ? "/confirm" : "/feedback"), { method: "POST",
      headers: { "Content-Type": "application/json", "X-Review": "1" },
      body: JSON.stringify({ request_id: d.pending, ...body }) });
    if ([401, 403, 404].includes(res.status)) return unavailable();
    if (res.status === 409) {
      video.submitted = true;
      receipt.value = tx("本轮已有提交，请刷新查看结果。");
      clearSaved();
      return;
    }
    if (res.status === 422) {
      d.pending = "";
      error.value = tx("请检查文字与时间范围后再提交。");
      return;
    }
    if (!res.ok) throw Error();
    const result = await res.json();
    if (result.request_id !== d.pending) throw Error();
    if (confirm) {
      if (result.version !== video.version || !result.confirmed_at) throw Error();
      video.confirmed_at = result.confirmed_at;
    } else receipt.value = tx("已收到 {0} 条修改意见", [result.count]);
    video.submitted = true;
    clearSaved();
  } catch { error.value = tx("回执尚未收到，请原样重试。"); }
  finally { busy.value = false; }
}
</script>

<template>
  <LocaleSwitch class="languages" />
  <section v-if="!film" class="intro">
    <div class="emblem" aria-hidden="true">▶</div>
    <h1>{{ tx("样片审看") }}</h1>
    <p>{{ error || (enter ? tx("边看边标记想改的地方，看完后一起交给制作人。") : tx("正在载入样片…")) }}</p>
    <button v-if="enter || error" class="primary" :disabled="busy" @click="load">{{ error ? tx("重新尝试") : tx("打开样片") }}</button>
    <small>{{ tx("仅供受邀人审看，请勿转发。") }}</small>
  </section>
  <template v-else>
    <header><div><small>{{ film.shop }}</small><h1>{{ film.product }}</h1></div><b>{{ tx("样片 V{0}", [showing?.version]) }}</b></header>
    <div class="layout">
      <section>
        <div v-if="film.previous" class="compare">
          <button :aria-pressed="old" :disabled="locked || draft.editing !== null" @click="seek(null,true)">
            {{ tx("原版 V{0}", [film.previous.version]) }}
          </button>
          <button :aria-pressed="!old" :disabled="locked || draft.editing !== null" @click="seek(null)">
            {{ tx("修改版 V{0}", [film.version]) }}
          </button>
        </div>
        <video ref="player" :key="String(old)" :src="base+(old ? '/media/previous' : '/media/final')"
          :poster="!old && film.has_cover ? base+'/media/cover' : undefined" @loadedmetadata="loaded"
          playsinline controls controlslist="nodownload" preload="auto" @timeupdate="sync" @seeked="sync"
          @error="mediaFailed = true" @loadeddata="mediaFailed = false"></video>
        <p v-if="mediaFailed" role="alert">{{ tx("暂时无法播放。") }}<button @click="player?.load()">{{ tx("重新加载") }}</button></p>
        <div class="row playbar">
          <time>{{ stamp(time) }} <small>/ {{ stamp(showing!.duration_ms) }}</small></time>
          <button v-if="old" @click="seek(null)">{{ tx("回到修改版") }}</button>
          <button v-else-if="!film.submitted && draft.editing === null && draft.notes.length < 100" :disabled="locked || mediaFailed" class="primary" @click="edit(-1)">＋ {{ tx("这里想改") }}</button>
        </div>
        <p v-if="film.message" class="message">{{ film.message }}</p>
      </section>
      <section class="notes">
        <FinalDecision v-if="film.package" :packet="film.package" :covers="film.covers" :base="base"
          :ready="!film.submitted && !mediaFailed && !locked && !draft.notes.length && draft.editing === null"
          @busy="busy = $event" @approved="approved" />
        <details v-if="film.previous" class="history">
          <summary>{{ tx("上轮意见") }} · V{{ film.previous.version }} · {{ film.previous.comments.length }}</summary>
          <article v-for="(n,i) in film.previous.comments" :key="i">
            <div class="row">
              <button v-if="n.start_ms !== null" class="at" :disabled="locked || draft.editing !== null"
                @click="seek(n.start_ms,true)">{{ when(n) }} ▶</button>
              <span v-else>{{ when(n) }}</span>
              <small>{{ tx(n.category) }} · {{ labels[n.status] }}</small>
            </div>
            <p>{{ n.text }}</p>
            <p v-if="n.result">{{ tx("本次变化") }} · {{ n.result }}</p>
            <button v-if="n.new_ms != null" class="at" :disabled="locked || draft.editing !== null" @click="seek(n.new_ms)">
              V{{ film.version }} · {{ stamp(n.new_ms) }} ▶
            </button>
          </article>
        </details>
        <div v-if="film.confirmed_at" class="done" role="status">
          <b>✓ {{ tx("已确认修改") }}</b>
          <h2>{{ tx("已确认 V{0} 的修改", [film.version]) }}</h2>
          <p>{{ reviewDate(film.confirmed_at) }}</p>
          <p>{{ tx("仅确认修改结果，不代表终审或交付。") }}</p>
        </div>
        <div v-else-if="film.submitted && !film.package?.approved_at" class="done" role="status">
          <b>✓ {{ tx("本轮已提交") }}</b><h2>{{ receipt || tx("制作人已收到反馈") }}</h2>
          <p>{{ tx("仍可在有效期内回看样片。如需补充，请联系制作人。") }}</p>
        </div>
        <p v-else-if="old">{{ tx("正在查看原版。请回到修改版提交意见或确认结果。") }}</p>
        <template v-else-if="!film.submitted">
          <div v-if="film.previous && !draft.notes.length && draft.editing === null" class="decision">
            <template v-if="confirming || draft.pending">
              <strong>{{ tx("确认 V{0} 的修改符合要求？", [film.version]) }}</strong>
              <p>{{ tx("确认后本轮不能再提意见。仅确认修改结果，不代表终审或交付。") }}</p>
              <div class="row">
                <button v-if="!draft.pending" @click="confirming = false">{{ tx("取消") }}</button>
                <button class="primary" data-testid="confirm-result" :disabled="busy" @click="submit(true)">
                  {{ busy ? tx("提交中…") : draft.pending ? tx("核对并重试原提交") : tx("确认修改结果") }}
                </button>
              </div>
            </template>
            <button v-else class="primary" data-testid="review-confirm" :disabled="mediaFailed"
              @click="confirming = true; player?.pause()">{{ tx("确认 V{0} 的修改", [film.version]) }}</button>
          </div>
          <div class="row"><h2>{{ tx("修改意见") }} · {{ draft.notes.length }}</h2>
            <button v-if="draft.editing === null && draft.notes.length < 100" :disabled="locked" @click="edit(-1, true)">＋ {{ tx("整片意见") }}</button>
          </div>
          <form v-if="draft.editing !== null" ref="form" @submit.prevent="saveNote">
            <div class="row">
              <strong>{{ item.start_ms === null ? tx("整片") : tx("时间标记") }}</strong>
              <select :aria-label="tx('意见类型')" v-model="item.category"><option v-for="c in categories" :key="c" :value="c">{{ tx(c) }}</option></select>
            </div>
            <div v-if="item.start_ms !== null" class="fields">
              <label>{{ tx("开始（秒）") }}<input type="number" required min="0" step="0.001" :max="last/1000" :value="item.start_ms/1000"
                @change="setTime('start_ms', $event)" /></label>
              <label>{{ tx("结束（选填）") }}<input type="number" min="0" step="0.001" :max="film.duration_ms/1000"
                :placeholder="tx('单点')" :value="item.end_ms === null ? '' : item.end_ms/1000" @change="setTime('end_ms', $event)" /></label>
            </div>
            <textarea v-model="item.text" rows="3" maxlength="1000" required :placeholder="tx('想怎么改？')" :aria-label="tx('修改内容')"></textarea>
            <p v-if="item.text.trim() && !valid">{{ tx("请核对时间，结束要晚于开始且在片长内。") }}</p>
            <div class="row">
              <button type="button" @click="draft.editing = null">{{ tx("取消") }}</button>
              <button class="primary" :disabled="!valid">{{ draft.editing < 0 ? tx("加入清单") : tx("保存修改") }}</button>
            </div>
          </form>
          <p v-else-if="!draft.notes.length">{{ tx("点「这里想改」暂停并标记当前时间，也可以直接给整片提意见。") }}</p>
          <article v-for="(n,i) in draft.notes" :key="i">
            <div class="row"><button class="at" @click="seek(n.start_ms)">{{ when(n) }}</button><small>{{ tx(n.category) }}</small></div>
            <p>{{ n.text }}</p>
            <div v-if="draft.editing === null && !locked" class="actions">
              <button @click="edit(i)">{{ tx("编辑") }}</button><button @click="draft.notes.splice(i,1)">{{ tx("删除") }}</button>
            </div>
          </article>
          <p v-if="offline">{{ tx("浏览器未能暂存草稿，请保留页面。") }}</p>
          <p v-if="error" role="alert">{{ error }}</p>
          <footer v-if="draft.editing === null && ((!film.previous && !film.package) || draft.notes.length)">
            <button class="primary" :disabled="busy || !draft.notes.length" @click="submit()">
              {{ busy ? tx("提交中…") : draft.pending ? tx("核对并重试原提交") : tx("提交本轮意见") }}
              {{ draft.notes.length ? ' · ' + draft.notes.length : '' }}
            </button>
          </footer>
        </template>
        <small>{{ film.package?.allowed ? tx("已开放下载") : tx("仅供审看") }} · {{ tx("有效至") }} {{ reviewDate(film.expires_at) }}</small>
      </section>
    </div>
  </template>
</template>
