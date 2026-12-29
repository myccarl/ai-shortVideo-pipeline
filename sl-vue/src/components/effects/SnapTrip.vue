<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { deleteStory, editStory, getStory, newStory, runStory, type Story, type StoryCatalog, type StoryLanguages, type StoryVoice, type StoryMode } from "@/api/effectsApi";
import { filesToPayload } from "@/api/ecomApi";
import { buildAuthorizedAssetUrl as url, extractApiError } from "@/api/webApi";
import { useAuthStore } from "@/stores/auth";
import LanguageChoices from "./LanguageChoices.vue";
import PictureSlot from "./PictureSlot.vue";

const props = defineProps<{id: string; data: StoryCatalog}>();
const emit = defineEmits<{close: []; open: [id?: string]}>();
const auth = useAuthStore();
const s = ref<Story>();
const file = ref<File|null>(null);
const error = ref("");
const busy = ref(false);
const step = ref(0);
const scene = ref(0);
const focus = ref(0);
const version = ref(0);
const dialog = ref<HTMLDialogElement>();
const ask = ref("");
const consent = ref(false);
const player = ref<HTMLVideoElement>();
const short = ref(false);
const show = ref(false);
const selected = ref("full");
const saved = ref("");
const example = computed(() => props.data.jobs.find(j => j.example));
const locked = computed(() => busy.value || s.value?.running || s.value?.resume || s.value?.uncertain);
const quote = computed(() => s.value?.plans[ask.value]);
const current = computed(() => s.value?.versions[version.value]);
const indices = computed(() => props.data.indices.flatMap((n,i) => n===scene.value ? [i] : []));
const steps = [tx("选主角"), tx("改分镜"), tx("确认生成"), tx("看片导出")];
const voices = {en:tx("英式青年男声"), ru:tx("俄语青年男声 · 试用"), zh:tx("普通话青年男声")};
const names = {en:tx("英语"), ru:tx("俄语"), zh:tx("中文")};
const tracks: Record<StoryMode,StoryVoice[]> = {
  both:["en","zh"], en_ru:["en","ru"], ru_en:["ru","en"], ru_zh:["ru","zh"],
  zh_ru:["zh","ru"], zh_en:["zh","en"], en:["en"], ru:["ru"], zh:["zh"], off:[],
};
const modes = Object.fromEntries(Object.entries(tracks).map(([key,langs]) =>
  [key, langs.length === 2 ? tx("{0}在上 · {1}在下", langs.map(l => names[l])) : langs.length ? names[langs[0]] : tx("无字幕")]));
const initial = ref<StoryLanguages>({voice:"en",mode:"both"});
const languages = computed<StoryLanguages>(() => s.value ?? initial.value);
const fields = computed(() => [...new Set([languages.value.voice, ...tracks[languages.value.mode]])]);
const languageWarning = computed(() => languages.value.voice === "ru");
function resetLines(){
  const story=s.value;
  if (!story) return;
  for (const i of indices.value) for (const lang of fields.value) story.lines[i][lang]=props.data.defaults[i][lang];
}
const money = (n:number) => "¥"+n.toFixed(2);
const stamp = () => JSON.stringify([s.value?.lines, s.value?.voice, s.value?.mode, s.value?.approved]);
const dirty = computed(() => s.value && stamp() !== saved.value);
let timer: ReturnType<typeof setTimeout>;
let gone = false;
function accept(v: Story) {
  s.value = v;
  saved.value = stamp();
  if (v.running && !gone) timer = setTimeout(() => refresh(false), 2600);
}
function pick(i: number) {
  scene.value = i;
  focus.value = props.data.indices.indexOf(i);
}
async function work(fn: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try { await fn(); } catch(e) {
    const detail = (e as {response?: {data?: {detail?: unknown}}}).response?.data?.detail;
    error.value = Array.isArray(detail) ? tx("请检查英文和译文是否为空、含有双引号，或校时数值是否超出范围。") : extractApiError(e);
  }
  finally { busy.value = false; }
}
async function refresh(initial = true) {
  clearTimeout(timer);
  await work(async () => {
    const prev = s.value?.versions.length ?? 0;
    const v = await getStory(props.id);
    if(gone) return;
    accept(v);
    if (initial && v.approved) step.value = v.versions.length ? 3 : 1;
    if (!v.running) {
      if (v.versions.length > prev) { version.value=0; step.value=3; }
      else if (!v.approved) step.value=0;
      if(!initial) void auth.load();
    }
  });
}
function save(to?: number, approve = false) {
  void work(async () => {
    if (!s.value) return;
    if (dirty.value || approve) accept(await editStory({...s.value,approved:approve || s.value.approved}));
    if (to !== undefined) { step.value = to; window.scrollTo({top:0}); }
  });
}
function create() {
  void work(async () => {
    if (!file.value) return;
    const [image] = await filesToPayload([file.value]);
    emit("open", (await newStory(image,initial.value)).id);
  });
}
function confirm(action: string) {
  if (busy.value) return;
  ask.value=action; consent.value=false;
  dialog.value?.showModal();
}
function submit() {
  dialog.value?.close();
  void work(async () => {
    if (!s.value) return;
    if(ask.value==="delete") { await deleteStory(s.value); emit("close"); return; }
    accept(await runStory(s.value, ask.value, consent.value));
  });
}
function seek(ms:number) {
  const v = player.value;
  if (!v) return;
  v.currentTime=ms/1000;
  void v.play();
}
function openScene(i:number) { pick(i); step.value=1; }
async function watchExample(trial:boolean) {
  short.value=trial; show.value=true;
  await nextTick();
  void player.value?.play();
}
function leave(fresh=false) {
  if (dirty.value && !window.confirm(tx("还有未保存的改动，确定放弃吗？"))) return;
  if(fresh) emit("open"); else emit("close");
}
onMounted(() => { if(props.id) void refresh(); });
onBeforeUnmount(()=>{ gone=true; clearTimeout(timer); });
</script>

<template>
 <main class="trip">
  <header class="bar">
    <button class="link" @click="leave()">← {{tx("特效短片")}}</button><span class="muted">/　{{tx("照片故事")}}</span>
    <span class="grow"></span><button v-if="s" class="link" :disabled="locked" @click="confirm('delete')">{{tx("删除作品")}}</button>
  </header>
  <nav>
    <button v-for="(title,i) in steps" :key="i" :class="{here:i===step}" :disabled="locked || !s || (i>0 && !s.approved) || (i===3&&!s.versions.length)" @click="save(i)"><span>0{{i+1}}</span> {{title}}</button>
  </nav>
  <p v-if="error" role="alert" class="alert">{{error}} <button v-if="id" class="link" @click="refresh()">{{tx("重新加载")}}</button></p>
  <template v-if="!id">
    <section class="hero">
      <div>
        <div class="gold">{{tx("照片故事")}}　 /　 01　　9∶16</div>
        <h1>{{tx("响指旅行")}}</h1>
        <p>{{tx("一张自拍，演完五场喜剧。")}}<br/>{{tx("从江边火锅到云海，一个响指，又掉进了海底。")}}</p>
        <div class="bar" v-if="example">
          <button class="primary" @click="watchExample(false)">▶　{{tx("看 30 秒成片")}}</button>
          <button class="link" @click="watchExample(true)">{{tx("试听 12 秒原声")}}</button>
        </div>
      </div>
      <video v-if="example && show" :key="String(short)" ref="player" controls playsinline :src="url((short ? example.short : example.example)!)"/>
      <div v-else-if="example?.stills?.length===3" class="strip">
        <div v-for="(src,i) in example.stills" :key="src">
          <img :src="url(src)" :alt="txServer(data.scenes[i+1][0])"/><span>{{txServer(data.scenes[i+1][0])}}</span>
        </div>
      </div>
      <img v-else src="@/assets/snap-trip.svg" class="art" :alt="tx('山顶云海与海底')"/>
    </section>
    <div class="cols">
      <section class="panel bar">
        <div style="width:106px;flex-shrink:0"><PictureSlot v-model="file" ratio="9/16" :label="tx('选照片')" @problem="error=$event"/></div>
        <div><h3>{{tx("谁来演？")}}</h3><p>{{tx("选一张你有权使用的单人正面照。")}}<br/>{{tx("五官清楚、嘴唇无遮挡，尽量居中。")}}</p>
        <button class="primary" :disabled="!file || busy" @click="create">{{tx("保存到工作区 · 免费")}} →</button></div>
      </section>
      <section class="panel">
        <h3>{{tx("口播和字幕")}}</h3>
        <LanguageChoices v-model:voice="initial.voice" v-model:mode="initial.mode" :voices="voices" :modes="modes"/>
        <p>{{tx("示例使用英式英语。新作品可独立选择口播和字幕，分镜中可逐句调整。")}}</p>
        <p v-if="languageWarning" class="note">{{tx("俄语发音可能不稳定，建议先试拍。已生成的片段会计费。")}}</p>
        <small>{{tx("照片保留至删除作品，仅工作区可见。生成前会说明发送给可灵的素材和费用。")}}</small>
      </section>
    </div>
  </template>
  <template v-else-if="s">
    <div class="bar summary"><h2>{{tx("响指旅行")}}</h2><span class="gold">{{txServer(s.status)}}</span>
      <span class="grow"></span><small>{{tx("本作品已结算 {0}", [money(s.spent)])}} <span v-if="s.held"> · {{tx("本次上限 {0}", [money(s.held)])}}</span></small>
      <button v-if="!locked && (dirty || step===1)" class="link" @click="save()">{{dirty?tx('保存改动'):tx('已保存')}}</button>
    </div>
    <p v-if="s.error" class="alert">{{txServer(s.error)}}</p>
    <div v-if="s.running" class="rail">
      <div v-for="(r,i) in s.refs" :key="i">
        <img v-if="r" :src="url(r)" alt=""/><div v-else class="empty">{{tx("待生成")}}</div>{{txServer(data.scenes[i][0])}}
      </div>
    </div>
    <p v-if="s.running" class="note">{{tx("可以离开页面，稍后从「我的短片」继续查看。已完成的片段会保留。")}}</p>
    <button v-if="s.resume" class="primary" :disabled="busy" @click="ask='resume';submit()">{{tx("取回并核对原任务 · 不重新下单")}}</button>
    <p v-if="s.uncertain" class="alert">{{tx("未取得回执，请联系管理员核对订单，勿重复购买。")}}</p>
    <fieldset v-if="step===0 && !s.running" :disabled="locked">
      <div class="stage">
        <div class="frame"><img :src="url(s.refs[scene] || s.source)" :alt="tx('当前人物对照')"/></div>
        <section>
          <div class="gold">{{s.refs[scene] ? tx("{0} · 定妆参考", [txServer(data.scenes[scene][0])]) : tx('已选照片')}}</div>
          <h2 class="my-3">{{!s.refs[0]?tx('先确认主角'):s.refs.every(Boolean)?tx('这五场都像你吗？'):tx('确认造型，再换场景')}}</h2>
          <p>{{tx("检查脸型、五官、发型和黑色 T 恤。所有场景沿用同一张定妆照，回家时保留湿发。")}}</p>
          <div class="rail" v-if="s.refs[0]">
            <button v-for="(r,i) in s.refs" :key="i" :class="{chosen:scene===i}" @click="pick(i)">
              <img v-if="r" :src="url(r)" alt=""/><div v-else class="empty">{{tx("待生成")}}</div>{{txServer(data.scenes[i][0])}}
            </button>
          </div>
          <div class="bar">
            <button v-if="s.plans.portrait && scene===0" :class="s.refs[0]?'link':'primary'" @click="confirm('portrait')">{{s.refs[0]?tx('重做主角'):tx('生成定妆照')}} · {{money(s.plans.portrait.total)}}</button>
            <button v-if="scene>0 && s.plans['ref'+scene]" class="link" @click="confirm('ref'+scene)">{{tx("单独换这张")}} · {{money(s.plans['ref'+scene].total)}}</button>
            <button v-if="s.plans.looks" class="primary" @click="confirm('looks')">{{tx("确认主角，补齐 {0} 场", [s.plans.looks.rows.length])}} · {{money(s.plans.looks.total)}}</button>
            <button v-if="s.refs.every(Boolean)" class="primary" @click="save(1,true)">{{tx("确认五场人物，去改分镜")}} →</button>
          </div>
          <button class="link mt-6" @click="leave(true)">{{tx("换一张照片新建")}}</button>
        </section>
      </div>
    </fieldset>
    <details v-if="s.review" class="note">
      <summary>{{tx("试听待核对的原片")}}</summary>
      <video controls playsinline :src="url(s.review)" preload="metadata"/>
    </details>
    <fieldset v-if="step===1" :disabled="locked">
      <LanguageChoices v-model:voice="s.voice" v-model:mode="s.mode" :voices="voices" :modes="modes"/>
      <p v-if="languageWarning" class="note">{{tx("俄语发音可能不稳定，建议先试拍。已生成的片段会计费。")}}</p>
      <div class="rail">
        <button v-for="(r,i) in s.refs" :key="i" :class="{chosen:scene===i}" @click="pick(i)">
          <img :src="url(r)" alt=""/>{{txServer(data.scenes[i][0])}} <small>{{tx("{0} 秒",[data.scenes[i][1]/1000])}}</small>
        </button>
      </div>
      <div class="stage">
        <div class="frame"><img :src="url(s.refs[scene])" :alt="tx('分镜字幕预览')"/>
          <div class="subs" v-if="focus>=0 && s.mode!=='off'">
            <div v-for="lang in tracks[s.mode]" :key="lang" :lang="lang">{{s.lines[focus][lang]}}</div>
          </div>
        </div>
        <section class="panel">
          <h3>{{txServer(data.scenes[scene][0])}}</h3>
          <p>{{txServer(data.scenes[scene][3])}}</p>
          <div class="line" v-for="i in indices" :key="i" @focusin="focus=i">
            <span>{{i+1}}</span>
            <label v-for="lang in fields" :key="lang">
              {{lang===s.voice ? tx("口播") : tx("字幕")}} · {{names[lang]}}
              <input :aria-label="tx('第 {0} 句 · {1}', [i+1,names[lang]])" :lang="lang"
                :maxlength="lang==='zh'?28:65" v-model="s.lines[i][lang]"/>
            </label>
          </div>
          <p v-if="indices.length" class="note">{{tx("同语言的口播和字幕共用台词。只改字幕语言或译文可复用原片。更换口播语言会按新对白重新生成嘴形。")}}</p>
          <div class="bar"><button v-if="indices.length" class="link" @click="resetLines">{{tx("还原本场台词")}}</button><span class="grow"></span><button class="primary" @click="save(2)">{{tx("保存并查看费用")}} →</button></div>
        </section>
      </div>
    </fieldset>
    <fieldset v-if="step===2 && s.plans.full" :disabled="locked" class="cols">
      <section class="panel"><h3>{{tx("这次拍多长？")}}</h3>
        <div class="bar my-5"><button class="option" :class="{chosen:selected==='trial'}" @click="selected='trial'">{{tx("12 秒试片")}}</button><button class="option" :class="{chosen:selected==='full'}" @click="selected='full'">{{tx("30 秒完整版")}}</button></div>
        <template v-if="selected==='trial'"><p>{{tx("试片使用下列四句口播，费用单独计算。")}}</p><div v-for="(t,i) in s.trial" :key="i" class="my-2">{{t}}</div></template>
        <p v-else>{{tx("五个场景，11 句对白。两段使用相同的主角参考，以蒸汽接云海。")}}</p>
        <p class="gold">{{voices[s.voice]}}<br/>{{tx("字幕")}} · {{modes[s.mode]}}</p>
        <button class="link" @click="step=1">{{tx("修改语言")}} →</button>
        <p v-if="languageWarning" class="note">{{tx("俄语发音可能不稳定，建议先试拍。已生成的片段会计费。")}}</p>
        <small class="block mt-3">720 × 1280 · 9∶16<br/>{{tx("声线和嘴形随生成结果变化，请在成片中逐句检查。")}}</small>
      </section>
      <section class="panel">
        <h3>{{tx("本次新增费用")}}</h3>
        <p v-for="row in s.plans[selected].rows" :key="row.unit" class="bar">{{txServer(row.label)}} <span class="grow"></span>{{money(row.cny)}}</p>
        <p v-if="!s.plans[selected].total">{{tx("复用已有原片，在本地重新合成。")}}</p>
        <button v-if="selected==='trial' && s.plans.redoTrial" class="link" @click="confirm('redoTrial')">{{tx("重拍试片")}} · {{money(s.plans.redoTrial.total)}}</button>
        <div class="gold text-4xl my-5">{{money(s.plans[selected].total)}}</div>
        <button class="primary" @click="confirm(selected)">{{s.plans[selected].total?tx('核对并生成'):tx('免费重新合成')}}</button>
        <div v-if="selected==='full'" class="bar mt-5">
          <template v-for="k in ['redoA','redoB']" :key="k"><button v-if="s.plans[k]" class="link" @click="confirm(k)">{{k==='redoA' ? tx("重拍前段 11 秒") : tx("重拍后段 19 秒")}} · {{money(s.plans[k].total)}}</button></template>
        </div>
      </section>
    </fieldset>
    <section v-if="step===3 && current" class="stage">
      <video ref="player" controls playsinline preload="metadata" :key="current.video" :src="url(current.video)"/>
      <div>
        <div class="bar">
          <select :aria-label="tx('作品版本')" v-model="version"><option v-for="(v,i) in s.versions" :value="i" :key="v.video">V{{s.versions.length-i}}　{{v.kind==='trial'?tx('12 秒试片'):tx("30 秒成片")}} · {{names[v.voice]}} · {{modes[v.mode]}}</option></select>
          <a class="gold" :href="url(current.video+'?download=1')" download>{{tx("视频")}} ↓</a><a v-if="current.srt" class="gold" :href="url(current.srt+'?download=1')" download>SRT ↓</a>
        </div>
        <p>{{tx("口播")}} · {{names[current.voice]}}　/　{{tx("字幕")}} · {{modes[current.mode]}}</p>
        <button class="link" :disabled="locked" @click="selected=current.kind; openScene(0)">{{tx("修改语言")}} →</button>
        <p v-for="w in current.warnings" :key="w" class="alert">{{txServer(w)}}</p>
        <p v-if="current.kind==='trial'">{{tx("试听发音并核对各场人物。试片费用单独计算。")}}</p>
        <template v-else>
          <div v-for="(row,i) in data.scenes" class="jump" :key="i">
            <button @click="seek(row[1])"><span class="gold">▶　{{tx("{0} 秒",[row[1]/1000])}}</span>　{{txServer(row[0])}}</button>
            <button class="link" :disabled="locked" @click="openScene(i)">{{tx("改分镜")}} ↗</button>
          </div>
          <details v-if="current===s.versions.find(v=>v.kind==='full' && v.voice===s!.voice) && s.plans.full?.total===0"><summary>{{tx("逐句回放与校时　·　{0} 句",[s.lines.length])}}</summary>
            <p>{{tx("字幕起止和声音提前量均为毫秒。声音偏晚可填正值，偏早填负值。相对原片调整，重新合成后生效。")}}</p>
            <fieldset :disabled="locked">
              <div class="timing" v-for="(l,i) in s.lines" :key="i">
                <button @click="seek(Math.max(0,l.start-220))">▶ {{l[s.voice]}}</button>
                <label>{{tx("开始")}}<input type="number" min="0" max="30000" step="10" v-model.number="l.start"/></label>
                <label>{{tx("结束")}}<input type="number" min="0" max="30000" step="10" v-model.number="l.end"/></label>
                <label>{{tx("声音提前")}}<input type="number" min="-180" max="180" step="10" v-model.number="l.advance"/></label>
              </div>
            </fieldset>
          </details>
        </template>
        <div class="bar mt-5"><button class="primary" :disabled="locked" @click="selected='full';save(2)">{{current.kind==='trial'?tx('查看完整版费用'):tx('重新合成或分段重拍')}} →</button><button class="link" @click="leave(true)">{{tx("换主角做同款")}}</button></div>
        <p>{{tx("发布时请按平台要求标明 AI 生成。编辑作用于当前草稿，已导出的版本会保留。")}}</p>
      </div>
    </section>
  </template>
  <dialog ref="dialog" @click.self="dialog?.close()">
    <section class="panel" v-if="ask==='delete'">
      <h3>{{tx("删除这部作品？")}}</h3><p>{{tx("工作区的照片、定妆图、视频和全部版本会一起删除，无法恢复。")}}</p>
      <div class="bar"><button class="link" @click="dialog?.close()">{{tx("取消")}}</button><button class="primary" @click="submit">{{tx("确认删除")}}</button></div>
    </section>
    <section class="panel" v-else-if="quote">
      <h3>{{quote.total?tx('确认可灵生成'):tx('本地合成')}}</h3>
      <p v-if="s && ['trial','redoTrial','full','redoA','redoB'].includes(ask)" class="gold">{{voices[s.voice]}} · {{tx("字幕")}} · {{modes[s.mode]}}</p>
      <p v-for="row in quote.rows" :key="row.unit" class="bar">{{txServer(row.label)}}<span class="grow"></span>{{money(row.cny)}}</p>
      <p v-if="ask==='portrait' && s?.refs[0]" class="alert">{{tx("重做主角后需要另行生成其余四张参考图和视频，已导出版本保留。")}}</p>
      <p v-if="!quote.available" class="alert">{{tx("当前账户未开放可灵。可保留草稿，或使用已有素材合成。")}}</p>
      <template v-else-if="quote.total">
        <p>{{tx("本次上限 {0}，按工作区配置计费。提交后无法撤销，不自动重拍。",[money(quote.total)])}}</p>
        <label class="check"><input type="checkbox" v-model="consent"/>{{ask.startsWith('ref') || ['portrait','looks'].includes(ask) ? tx("我有权使用这些素材，同意将照片和人物参考发给可灵 Image 4.0，并确认付费。") : tx("我有权使用这些素材，同意将人物参考和台词发给可灵 4.0 Flash，并确认付费。")}}</label>
      </template>
      <p v-else>{{tx("沿用已有原片，保存为新版本。不会调用可灵。")}}</p>
      <div class="bar mt-6"><button class="link" @click="dialog?.close()">{{tx("取消")}}</button><span class="grow"></span><button class="primary" :disabled="!quote.available || (quote.total>0&&!consent) || busy" @click="submit">{{quote.total?tx("确认生成 · {0}",[money(quote.total)]):tx('确认合成 · 免费')}}</button></div>
    </section>
  </dialog>
 </main>
</template>
<style scoped>
.trip{max-width:1160px;margin:auto;padding:26px clamp(16px,4vw,48px) 90px;color:#edf1fa}
.bar,nav,.jump,.check{display:flex;align-items:center;flex-wrap:wrap;gap:16px}
.grow{flex:1}.gold,.link,.here{color:#ead096}.muted,small,nav{color:#98a7c0;font-size:14px}
nav{margin:24px 0 32px;display:grid;grid-template-columns:repeat(4,1fr);gap:0}
nav button{padding:12px 6px 12px 0;overflow-wrap:anywhere;border-bottom:2px solid #28354a;text-align:left}
nav button.here{border-color:#e4c78a;opacity:1}
button:disabled,fieldset:disabled button{opacity:.46;cursor:not-allowed}
button:enabled:hover,a:hover{filter:brightness(1.2);text-decoration:underline;text-underline-offset:4px}
h1,h2,h3{font-family:theme("fontFamily.serif");font-weight:900;color:white;line-height:1.25}
h1{font-size:clamp(44px,7vw,86px);margin:18px 0}h2{font-size:32px}h3{font-size:23px}
p,small,.check{line-height:1.75}p{margin:16px 0;color:#bdc9dc}
.primary,.option{background:#e4ca96;border-radius:6px;padding:12px 18px;color:#101522;font-weight:600}
.hero,.cols,.stage{display:grid;grid-template-columns:1.15fr 1fr;gap:24px;align-items:center}
.hero{background:#0f1a2c;border:1px solid #253047;overflow:hidden;padding-left:5%;margin-bottom:24px}
.hero .art{height:365px;width:100%;object-fit:cover;object-position:50% 48%}
.hero video{height:390px}
.strip{display:grid;grid-template-columns:repeat(3,1fr);gap:4px;height:355px}
.strip div{position:relative;overflow:hidden}.strip img{width:100%;height:100%;object-fit:cover}
.strip span{overflow-wrap:anywhere;position:absolute;inset:auto 0 0;padding:42px 0 15px;background:linear-gradient(transparent,#080e1dce);text-align:center;font-size:14px}

.cols{grid-template-columns:1fr 1fr;align-items:stretch}
.panel,dialog{background:#101a2c;border:1px solid #28354b;border-radius:10px;padding:24px}
dialog{width:min(94vw,520px);max-height:90vh;overflow:auto;margin:auto;color:inherit;border:none;padding:0}
dialog::backdrop{background:#050912c9}.check{display:block}.check input{accent-color:#d8bd85;width:16px;height:16px;margin-right:10px}
.summary{margin-bottom:20px}
.stage{grid-template-columns:minmax(220px,32%) minmax(0,1fr);gap:clamp(20px,4vw,52px);align-items:start}
video,.frame{width:100%;background:#040811;aspect-ratio:9/16;max-height:72vh;object-fit:contain}
.stage video,.frame{position:sticky;top:12px}
.frame img{height:100%;width:100%;object-fit:contain}.subs{position:absolute;bottom:18%;left:6%;width:88%;text-align:center;font-size:clamp(12px,1.2vw,18px);font-weight:650;overflow-wrap:anywhere;text-shadow:0 1px 4px black,0 -1px 4px black}
.rail{display:grid;grid-template-columns:repeat(5,minmax(80px,1fr));overflow-x:auto;gap:8px;margin-bottom:24px}
.rail button,.option{overflow-wrap:anywhere;background:#101827;border:1px solid #2e3b51;padding:8px;color:#d3dded;font-size:14px}
.rail img,.empty{width:100%;height:112px;object-fit:cover;object-position:50% 32%;margin-bottom:8px}
.empty{display:grid;place-items:center;color:#7889a4}
button.chosen{border-color:#e4ca96;color:#e4ca96}.line,.timing{display:grid;align-items:center;gap:8px;margin:12px 0;grid-template-columns:auto 1.3fr 1fr}
.line span,.timing label{font-size:12px;color:#9caec5}
input:not([type="checkbox"]),select{font-size:14px;color:white;padding:10px;border:1px solid #34415a;border-radius:5px;background:#0a1120;min-width:0}
input:focus{outline:1px solid #e4ca96}.alert,.note{padding:12px 16px;font-size:14px;border-left:2px solid #8ba9d7;background:#16233c}
.alert{border-color:#f4b59e;color:#ffd0b4}.jump{justify-content:space-between;padding:14px 0;border-bottom:1px solid #23334d}
summary{margin:16px 0;cursor:pointer;color:#e4ca96}.timing{grid-template-columns:1fr repeat(3,84px);text-align:left}.timing button{text-align:left}.timing input{width:100%}
.trip select{max-width:100%;text-overflow:ellipsis}
.trip .bar>*{min-width:0;overflow-wrap:anywhere}
.trip .timing label{overflow-wrap:anywhere}
:lang(ru) .trip h1,:lang(en) .trip h1{font-size:clamp(31px,4vw,54px);overflow-wrap:anywhere}
:lang(ru) .strip span,:lang(en) .strip span{font-size:13px;padding:30px 4px 10px}
:lang(ru) .hero,:lang(en) .hero{padding-block:14px}
:lang(ru) .hero .bar,:lang(en) .hero .bar{gap:12px}
@media(max-width:520px){nav button{display:flex;flex-direction:column;font-size:11px}.trip nav{align-items:stretch;gap:6px}.trip .timing label{font-size:11px}}
@media(min-width:681px) and (max-width:900px){
  .trip{padding:20px}.hero{padding-left:24px;grid-template-columns:1fr 1.1fr}
  h1{font-size:48px}.hero .bar{gap:8px}.strip{height:300px}
  .stage{grid-template-columns:210px 1fr;gap:18px}.panel{padding:16px}
  .cols{gap:14px}.primary{padding:10px 12px}.timing{grid-template-columns:1fr repeat(3,76px)}
  .line{grid-template-columns:auto 1fr}.line input:last-child{grid-column:2}
  .rail{grid-template-columns:repeat(5,minmax(68px,1fr))}.rail button{padding:4px}
}
@media(max-width:680px){
.strip{grid-row:1;height:215px}
.hero,.cols,.stage{grid-template-columns:1fr}.hero{padding:20px}.hero .art{height:175px;grid-row:1}
.frame,.stage video{position:relative;top:0;max-height:50vh;margin:auto;width:auto}
nav button{font-size:12px}.panel{padding:15px}.rail img{height:80px}.line{grid-template-columns:auto 1fr}.line input:last-child{grid-column:2}.timing{grid-template-columns:repeat(3,1fr)}.timing button{grid-column:1/-1}
}
.line{grid-template-columns:24px minmax(0,1fr);align-items:start}
.line label{grid-column:2;display:grid;gap:5px;font-size:12px;color:#bcc8dc}
.line input{width:100%;font-size:15px}
.line>span{padding-top:24px;color:#e4ca96}
.line+.line{border-top:1px solid #28354b;padding-top:14px}
</style>
