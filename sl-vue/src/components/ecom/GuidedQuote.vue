<script setup lang="ts">
/** 开拍前：逐镜看做法和价格，点「确认，开拍」之前不花视频钱。 */
import { computed, reactive, ref, watch } from "vue";
import { tx } from "@/i18n";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import { FOOTAGE_ACCEPT, clock, shotName, type ApprovePlanPayload, type GuidedPlan, type GuidedShot, type ShotSource } from "@/types/ecom";

const props = defineProps<{ plan: GuidedPlan; images: string[]; busy: boolean }>();
const emit = defineEmits<{ approve: [payload: ApprovePlanPayload]; footage: [index: number, file: File] }>();

const source = reactive<Record<number, ShotSource>>({});
const words = reactive<Record<number, string>>({});
watch(() => props.plan.shots.map((s) => [s.index, s.source] as const), (now, before) => {
  // 上传实拍后服务器会回新的做法；其他镜头保留这页上已经选的
  for (const [index, value] of now) {
    const old = before?.find(([i]) => i === index)?.[1];
    if (old !== value) source[index] = value;
    words[index] ??= props.plan.shots.find((s) => s.index === index)?.narration ?? "";
  }
}, { immediate: true });

const price = (s: GuidedShot, how: ShotSource) => (how === "ai" ? s.ai_price ?? 0 : 0);
const voice = computed(() => Math.max(0, props.plan.to_spend - props.plan.shots.reduce((sum, s) => sum + price(s, s.source), 0)));
const total = computed(() => props.plan.spent + voice.value + props.plan.shots.reduce((sum, s) => sum + price(s, source[s.index]), 0));
const over = computed(() => total.value > props.plan.budget + 0.004);
const long = computed(() => !!props.plan.target_sec && props.plan.seconds > props.plan.target_sec * 1.2);
const short = computed(() => !!props.plan.target_sec && props.plan.seconds < props.plan.target_sec * 0.85);
const raise = ref(false);
const raised = computed(() => Math.min(props.plan.max_budget, Math.ceil(total.value)));
const tooMuch = computed(() => total.value > props.plan.max_budget);

function pick(event: Event, index: number): void {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (file) emit("footage", index, file);
}

function approve(): void {
  emit("approve", {
    shots: props.plan.shots.map((s) => ({ index: s.index, source: source[s.index], narration: words[s.index].trim() || null })),
    total_cny: Number(total.value.toFixed(2)),
    budget_cny: over.value ? raised.value : null,
  });
}
</script>

<template>
  <section class="gv space-y-7" data-testid="guided-quote">
    <div class="gv-head">
      <h1>{{ tx("开拍前，先看清钱花在哪") }}</h1>
      <div class="flex flex-wrap gap-x-5 gap-y-2 text-sm">
        <span class="flex items-center gap-2"><span class="gv-dot" data-fill="ai" />{{ tx("AI 拍，花钱") }}</span>
        <span class="flex items-center gap-2"><span class="gv-dot" data-fill="local" />{{ tx("本机做，免费") }}</span>
        <span class="flex items-center gap-2"><span class="gv-dot" data-fill="footage" />{{ tx("你的实拍，免费") }}</span>
      </div>
    </div>

    <p v-if="plan.requoted" role="status" class="rounded-[10px] bg-neutral-100 px-4 py-3 text-base" data-testid="quote-again">
      {{ tx("改过的台词念出来更长，总价比你确认的高，所以还没开拍。请再看一遍。") }}
    </p>

    <p v-if="long" role="status" class="rounded-[10px] bg-neutral-100 px-4 py-3 text-base" data-testid="quote-long">
      {{ tx("这一版约 {0} 秒，比你选的 {1} 秒长。把台词改短，片子和花费都会跟着降。", [Math.round(plan.seconds), plan.target_sec]) }}
    </p>

    <p v-if="short" role="status" class="rounded-[10px] bg-neutral-100 px-4 py-3 text-base" data-testid="quote-short">
      {{ tx("这一版约 {0} 秒，比你选的 {1} 秒短。多半是商品详情太少：可以在下面把台词写长，或者补几条卖点再做一条。", [Math.round(plan.seconds), plan.target_sec]) }}
    </p>

    <div class="gv-strip" aria-hidden="true">
      <div v-for="s in plan.shots" :key="s.index" :style="{ flex: `${s.seconds} 1 0` }">
        <span class="gv-pic"><img v-if="images[s.image_index]" :src="buildAuthorizedAssetUrl(images[s.image_index])" alt="" /></span>
        <span class="gv-bar" :data-fill="source[s.index]" />
        <span>{{ clock(s.start) }}</span>
      </div>
    </div>

    <table class="gv-table">
      <thead>
        <tr>
          <th scope="col" class="w-[8%]">{{ tx("时间") }}</th>
          <th scope="col" class="w-[17%]">{{ tx("画面") }}</th>
          <th scope="col">{{ tx("配音（点一下就能改）") }}</th>
          <th scope="col" class="w-[31%]">{{ tx("怎么做") }}</th>
          <th scope="col" class="w-[9%] !text-right">{{ tx("花费") }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="s in plan.shots" :key="s.index" :data-testid="`quote-shot-${s.index}`">
          <td>{{ clock(s.start) }}</td>
          <th scope="row">{{ shotName(s) }}</th>
          <td class="gv-wide">
            <textarea v-model="words[s.index]" rows="1" maxlength="60" class="gv-line" :disabled="busy" :aria-label="tx('第 {0} 镜的配音', [s.index + 1])" />
          </td>
          <td class="gv-wide">
            <div v-if="s.type !== 'cta'" class="gv-seg" role="group" :aria-label="tx('第 {0} 镜怎么做', [s.index + 1])">
              <button v-if="s.ai_price !== null" type="button" data-source="ai" :disabled="busy" :aria-pressed="source[s.index] === 'ai'" @click="source[s.index] = 'ai'">{{ tx("AI 拍") }}</button>
              <button type="button" data-source="local" :disabled="busy" :aria-pressed="source[s.index] === 'local'" @click="source[s.index] = 'local'">{{ s.type === "part" ? tx("本机做") : tx("本机慢推") }}</button>
              <button v-if="s.source === 'footage'" type="button" data-source="footage" :disabled="busy" :aria-pressed="source[s.index] === 'footage'" @click="source[s.index] = 'footage'">{{ tx("你的实拍") }}</button>
              <label>
                {{ s.source === "footage" ? tx("换一条") : tx("用实拍") }}
                <input type="file" class="sr-only" :accept="FOOTAGE_ACCEPT" :disabled="busy" :data-testid="`quote-footage-${s.index}`" @change="pick($event, s.index)" />
              </label>
            </div>
            <span v-else class="inline-flex items-center gap-2"><span class="gv-dot" data-fill="local" />{{ tx("本机做") }}</span>
          </td>
          <td class="!text-right font-semibold max-md:order-none">¥{{ price(s, source[s.index]) ? price(s, source[s.index]).toFixed(2) : "0" }}</td>
        </tr>
      </tbody>
    </table>

    <div class="gv-foot">
      <div class="flex flex-wrap items-baseline gap-x-5 gap-y-1">
        <strong class="text-[44px] leading-none tracking-tight font-semibold" data-testid="quote-total">¥{{ total.toFixed(2) }}</strong>
        <span class="text-base">
          {{ tx("含写分镜和配音 ¥{0}。最多花 ¥{1}，不会自动重拍。", [(plan.spent + voice).toFixed(2), plan.budget.toFixed(0)]) }}
        </span>
        <label v-if="over && !tooMuch" class="flex items-center gap-2 basis-full font-medium">
          <input v-model="raise" type="checkbox" class="w-5 h-5 accent-neutral-900" data-testid="quote-raise" />
          {{ tx("超过上限了。同意把这条片子的上限提高到 ¥{0}", [raised]) }}
        </label>
        <span v-else-if="tooMuch" class="basis-full font-medium">{{ tx("超过单条最高 ¥{0}，请把一些镜头改成本机慢推。", [plan.max_budget]) }}</span>
      </div>
      <button type="button" class="gv-btn gv-main" data-testid="quote-approve" :disabled="busy || tooMuch || (over && !raise)" @click="approve">
        {{ busy ? tx("处理中...") : tx("确认，开拍") }}
      </button>
    </div>
  </section>
</template>
