<script setup lang="ts">
import { tx } from "@/i18n";
import LocaleSwitch from "@/components/layout/LocaleSwitch.vue";
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { categories, randomKey, reviewDate, stamp, when, type Note } from "./notes";

type Film = { shop: string; product: string; version: number; expires_at: string; duration_ms: number;
  has_cover: boolean; message: string; submitted: boolean };
type Draft = { notes: Note[]; editing: number | null; item: Note; pending: string };
const props = defineProps<{ id: string; inviteKey?: string }>();
const base = "/api/v1/review/" + encodeURIComponent(props.id);
const film = ref<Film>();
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
const last = computed(() => (film.value?.duration_ms || 1) - 1);
const valid = computed(() => {
  const { start_ms: a, end_ms: b, text } = item.value;
  return text.trim() && (a === null || (a >= 0 && a <= last.value && (b === null || (b > a && b <= last.value+1))));
});
const locked = computed(() => busy.value || !!draft.value.pending);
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
function sync() {
  if (player.value) time.value = Math.min(last.value, Math.round(player.value.currentTime * 1000));
}
function seek(ms: number | null) {
  if (!player.value || ms === null) return;
  player.value.pause();
  player.value.currentTime = ms / 1000;
  player.value.scrollIntoView({ block: "nearest" });
}
async function edit(index: number, whole = false) {
  player.value?.pause();
  sync();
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
async function submit() {
  const d = draft.value;
  if (busy.value || !film.value || !d.notes.length || d.editing !== null) return;
  busy.value = true;
  error.value = "";
  d.pending ||= randomKey();
  persist();
  try {
    const res = await fetch(base + "/feedback", { method: "POST",
      headers: { "Content-Type": "application/json", "X-Review": "1" },
      body: JSON.stringify({ request_id: d.pending, comments: d.notes }) });
    if ([401, 403, 404].includes(res.status)) return unavailable();
    if (res.status === 409) {
      film.value.submitted = true;
      receipt.value = tx("本轮已收到另一份意见，请联系制作人核对。");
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
    receipt.value = tx("已收到 {0} 条修改意见", [result.count]);
    film.value.submitted = true;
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
    <header><div><small>{{ film.shop }}</small><h1>{{ film.product }}</h1></div><b>{{ tx("样片 V{0}", [film.version]) }}</b></header>
    <div class="layout">
      <section>
        <video ref="player" :src="base+'/media/final'" :poster="film.has_cover ? base+'/media/cover' : undefined"
          playsinline controls controlslist="nodownload" preload="auto" @timeupdate="sync" @seeked="sync"
          @error="mediaFailed = true" @loadeddata="mediaFailed = false"></video>
        <p v-if="mediaFailed" role="alert">{{ tx("暂时无法播放。") }}<button @click="player?.load()">{{ tx("重新加载") }}</button></p>
        <div class="row playbar">
          <time>{{ stamp(time) }} <small>/ {{ stamp(film.duration_ms) }}</small></time>
          <button v-if="!film.submitted && draft.editing === null && draft.notes.length < 100" :disabled="locked || mediaFailed" class="primary" @click="edit(-1)">＋ {{ tx("这里想改") }}</button>
        </div>
        <p v-if="film.message" class="message">{{ film.message }}</p>
      </section>
      <section class="notes">
        <div v-if="film.submitted" class="done" role="status">
          <b>✓ {{ tx("本轮已提交") }}</b><h2>{{ receipt || tx("制作人已收到反馈") }}</h2>
          <p>{{ tx("仍可在有效期内回看样片。如需补充，请联系制作人。") }}</p>
        </div>
        <template v-else>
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
          <footer v-if="draft.editing === null">
            <button class="primary" :disabled="busy || !draft.notes.length" @click="submit">
              {{ busy ? tx("提交中…") : draft.pending ? tx("核对并重试原提交") : tx("提交本轮意见") }}
              {{ draft.notes.length ? ' · ' + draft.notes.length : '' }}
            </button>
          </footer>
        </template>
        <small>{{ tx("仅供审看") }} · {{ tx("有效至") }} {{ reviewDate(film.expires_at) }}</small>
      </section>
    </div>
  </template>
</template>
