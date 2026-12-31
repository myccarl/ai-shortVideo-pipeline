<script setup lang="ts">
/** 收片：看成片、看花了多少，只改需要改的那一镜。 */
import { computed, reactive, ref } from "vue";
import { tx } from "@/i18n";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import { FOOTAGE_ACCEPT, clientFee, clock, shotName, type GuidedPlan, type RewriteLinesPayload, type ShotDecisionPayload } from "@/types/ecom";

const props = defineProps<{ plan: GuidedPlan; video: string; poster: string; download: string; review: string; busy: boolean }>();
const emit = defineEmits<{ decide: [index: number, payload: ShotDecisionPayload]; footage: [index: number, file: File]; lines: [payload: RewriteLinesPayload] }>();

const player = ref<HTMLVideoElement | null>(null);
const at = ref(0);
const shot = computed(() => props.plan.shots[at.value] ?? props.plan.shots[0]);
const fee = clientFee();
const after = computed(() => props.plan.spent + (shot.value.ai_price ?? 0));
const raised = computed(() => (after.value > props.plan.budget + 0.004 ? Math.ceil(after.value) : null));
const others = computed(() => shot.value.takes.filter((t) => !t.selected || shot.value.source !== "ai"));
const made = { ai: tx("AI 拍"), local: tx("本机做"), footage: tx("你的实拍") };

// 台词可以一次改好几句，最后一起配音、合成一次
const words = reactive<Record<number, string>>(Object.fromEntries(props.plan.shots.map((s) => [s.index, s.narration])));
const changed = computed(() => props.plan.shots.filter((s) => words[s.index].trim() !== s.narration));
const empty = computed(() => changed.value.some((s) => !words[s.index].trim()));
const voiceCost = computed(() => changed.value.reduce((sum, s) => sum + words[s.index].trim().length, 0) * (props.plan.voice_cny_per_char ?? 0));
const lineRaise = computed(() => (props.plan.spent + voiceCost.value > props.plan.budget - 0.01 ? Math.ceil(props.plan.spent + voiceCost.value + 0.01) : null));
/** 新台词念得比拍好的画面长多少秒，按这一句原来的语速估 */
const overrun = computed(() => {
  const s = shot.value, clip = s.clip_seconds;
  if (!clip || words[s.index].trim() === s.narration) return 0;
  const gap = 0.2 + (at.value === props.plan.shots.length - 1 ? 1 : 0);
  const speech = ((s.seconds - gap) * words[s.index].trim().length) / Math.max(1, s.narration.length);
  return Math.max(0, speech + gap - clip);
});
function undo(): void {
  for (const s of props.plan.shots) words[s.index] = s.narration;
}
function rewrite(): void {
  emit("lines", { lines: changed.value.map((s) => ({ index: s.index, narration: words[s.index].trim() })), budget_cny: lineRaise.value });
}

function go(index: number): void {
  at.value = index;
  if (player.value) player.value.currentTime = props.plan.shots[index].start + 0.05;
}
function follow(): void {
  const now = player.value?.currentTime ?? 0;
  if (player.value?.paused) return;
  at.value = Math.max(0, props.plan.shots.reduce((found, s, i) => (s.start <= now ? i : found), 0));
}
function pick(event: Event): void {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (file) emit("footage", shot.value.index, file);
}
</script>

<template>
  <section class="gv grid gap-8 lg:grid-cols-[380px_1fr]" data-testid="guided-review">
    <div class="rounded-[16px] p-7 flex items-center justify-center" data-fill="local">
      <video
        ref="player" data-testid="ecom-video" :src="video" :poster="poster || undefined" controls playsinline
        class="w-full max-w-[324px] aspect-[9/16] rounded-[14px] bg-neutral-900 object-contain" @timeupdate="follow"
      />
    </div>
    <div class="min-w-0 space-y-6">
      <div class="gv-head">
        <h1>{{ tx("拍好了，一共花 ¥{0}", [plan.spent.toFixed(2)]) }}</h1>
        <span v-if="fee" class="text-base">{{ tx("客户付 ¥{0}，剩 ¥{1}，没算你的时间", [fee, (fee - plan.spent).toFixed(2)]) }}</span>
      </div>

      <div class="gv-strip">
        <button
          v-for="(s, i) in plan.shots" :key="s.index" type="button" :aria-pressed="i === at" :data-testid="`review-shot-${s.index}`"
          :aria-label="tx('第 {0} 镜 {1}', [s.index + 1, shotName(s)])" :style="{ flex: `${s.seconds} 1 0` }" @click="go(i)"
        >
          <span class="gv-pic !h-[92px]" :style="i === at ? 'box-shadow: 0 0 0 3px #1e1e1e' : ''"><img v-if="s.frame_url" :src="buildAuthorizedAssetUrl(s.frame_url)" alt="" /></span>
          <span class="gv-bar mt-1" :data-fill="s.source" />
          <span>{{ clock(s.start) }}</span>
        </button>
      </div>

      <section class="border-t border-neutral-900 pt-5 space-y-4" :aria-label="tx('第 {0} 镜', [shot.index + 1])">
        <div class="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1">
          <h2>{{ tx("第 {0} 镜 {1}", [shot.index + 1, shotName(shot)]) }}</h2>
          <span class="flex items-center gap-2"><span class="gv-dot" :data-fill="shot.source" />{{ made[shot.source] }}</span>
        </div>
        <div class="space-y-2">
          <label class="block font-medium" :for="`line-${shot.index}`">{{ tx("台词") }}</label>
          <textarea
            :id="`line-${shot.index}`" v-model="words[shot.index]" rows="2" maxlength="60" class="gv-input" :disabled="busy"
            data-testid="review-line" @focus="player?.pause()"
          />
          <p v-if="overrun > 0.3" role="status" class="text-sm" data-testid="line-long">
            {{ tx("拍好的画面只有 {0} 秒，这句念完大约多出 {1} 秒，画面会停在最后一帧。", [shot.clip_seconds!.toFixed(1), overrun.toFixed(1)]) }}
          </p>
          <p v-if="shot.type === 'cta' && words[shot.index].trim() !== shot.narration" class="gv-soft text-sm">{{ tx("只改念的和字幕，画面上的价格和按钮文字不变。") }}</p>
        </div>
        <div v-if="changed.length" class="flex flex-wrap items-center gap-2.5" data-testid="line-actions">
          <button type="button" class="gv-btn gv-main" data-testid="review-rewrite" :disabled="busy || empty || (lineRaise ?? 0) > plan.max_budget" @click="rewrite">
            {{ tx("改好 {0} 句，重新合成 约 ¥{1}", [changed.length, Math.max(0.01, voiceCost).toFixed(2)]) }}<template v-if="lineRaise">{{ tx("，上限提高到 ¥{0}", [lineRaise]) }}</template>
          </button>
          <button type="button" class="gv-btn" data-testid="review-undo" :disabled="busy" @click="undo">{{ tx("撤销") }}</button>
          <p class="gv-soft text-sm w-full">{{ tx("只重新配音和合成，不重拍。其他镜头的台词也可以一起改。") }}</p>
        </div>
        <div v-if="shot.type !== 'cta' && !changed.length" class="flex flex-wrap gap-2.5">
          <button
            v-if="shot.ai_price !== null" type="button" class="gv-btn" data-testid="review-retake" :disabled="busy || (raised ?? 0) > plan.max_budget"
            @click="emit('decide', shot.index, { action: 'retake', budget_cny: raised })"
          >
            {{ shot.takes.length ? tx("重拍这一镜") : tx("改成 AI 拍") }} ¥{{ shot.ai_price.toFixed(2) }}<template v-if="raised">{{ tx("，上限提高到 ¥{0}", [raised]) }}</template>
          </button>
          <button v-if="shot.source !== 'local'" type="button" class="gv-btn" data-testid="review-local" :disabled="busy" @click="emit('decide', shot.index, { action: 'local' })">{{ tx("改用商品图慢推") }} ¥0</button>
          <label class="gv-btn focus-within:outline focus-within:outline-2" :aria-disabled="busy">
            {{ tx("换成我拍的") }} ¥0
            <input type="file" class="sr-only" :accept="FOOTAGE_ACCEPT" :disabled="busy" @change="pick" />
          </label>
        </div>
        <div v-if="others.length && !changed.length" class="space-y-2">
          <p class="gv-soft">{{ tx("这一镜拍过的其他版本，换回来不花钱") }}</p>
          <div class="flex flex-wrap gap-3">
            <div v-for="t in others" :key="t.take" class="w-[110px] space-y-2">
              <span class="gv-pic !h-[160px]"><video :src="buildAuthorizedAssetUrl(t.url)" muted loop playsinline controls preload="metadata" /></span>
              <button type="button" class="gv-btn w-full !px-2" :disabled="busy" :data-testid="`review-use-${t.take}`" @click="emit('decide', shot.index, { action: 'use', take: t.take })">{{ tx("用这条") }}</button>
            </div>
          </div>
        </div>
        <p v-if="!changed.length" class="gv-soft text-sm">{{ tx("改一镜后会在本机重新合成整条片子，其他镜头不动。") }}</p>
      </section>

      <div v-if="!changed.length" class="space-y-3">
        <div class="flex flex-wrap gap-2.5">
          <a v-if="download" :href="download" class="gv-btn gv-main" data-testid="review-download">{{ tx("导出成片") }}</a>
          <a v-if="review && !busy" :href="review" class="gv-btn !min-h-[56px]" data-testid="review-file">{{ tx("导出审片文件") }}</a>
        </div>
        <p class="gv-soft text-sm">{{ tx("审片文件发给客户，打开就能看片、写意见，里面没有花费。") }}</p>
      </div>
    </div>
  </section>
</template>
