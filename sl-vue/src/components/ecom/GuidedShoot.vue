<script setup lang="ts">
/** 拍摄中：看每一镜到哪了；有问题的镜头停下来，由人来定。 */
import { computed } from "vue";
import { tx, txServer } from "@/i18n";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import { FOOTAGE_ACCEPT, shotName, type GuidedPlan, type GuidedShot, type ShotDecisionPayload } from "@/types/ecom";

const props = defineProps<{ plan: GuidedPlan; images: string[]; status: string; busy: boolean }>();
const emit = defineEmits<{ decide: [index: number, payload: ShotDecisionPayload]; footage: [index: number, file: File]; proceed: [] }>();

const asking = computed(() => props.plan.shots.filter((s) => s.step === "needs"));
const active = computed(() => props.status === "running" || props.status === "queued");
const heading = computed(() => {
  if (asking.value.length) return tx("有 {0} 镜等你决定", [asking.value.length]);
  if (props.plan.remixing) return active.value ? tx("正在重新合成，不拍新镜头") : tx("重新合成停住了");
  if (!active.value) return tx("拍摄停住了");
  return props.plan.shots.every((s) => s.step === "done") ? tx("镜头齐了，正在合成") : tx("正在拍，好了会告诉你");
});
const fill = (s: GuidedShot) => (s.step === "needs" ? "needs" : s.step === "done" ? s.source : "todo");
const labels = { done: tx("好了"), needs: tx("等你决定"), decided: tx("已定，排队中"), filming: tx("正在做"), waiting: tx("还没开始") };
const reasons = { mismatch: tx("拍出来的商品和商品图不一样"), failed: tx("没拍成"), budget: tx("再拍就超过上限了") } as Record<string, string>;
const image = (s: GuidedShot) => props.images[s.image_index];
const lastTake = (s: GuidedShot) => s.takes[s.takes.length - 1];

const after = (s: GuidedShot) => props.plan.spent + props.plan.to_spend + (s.ai_price ?? 0);
const needsRaise = (s: GuidedShot) => after(s) > props.plan.budget + 0.004;
const raised = (s: GuidedShot) => Math.ceil(after(s));
function retake(s: GuidedShot): void {
  emit("decide", s.index, { action: "retake", budget_cny: needsRaise(s) ? raised(s) : null });
}
function pick(event: Event, index: number): void {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (file) emit("footage", index, file);
}
const width = (value: number) => `${Math.min(100, (100 * value) / (props.plan.budget || 1))}%`;
</script>

<template>
  <section class="gv space-y-7" data-testid="guided-shoot">
    <div class="gv-head">
      <h1 aria-live="polite">{{ heading }}</h1>
      <span class="gv-soft text-base">{{ tx("可以关掉这一页，拍好的镜头都会留着") }}</span>
    </div>

    <div class="gv-strip">
      <div v-for="s in plan.shots" :key="s.index" :style="{ flex: `${s.seconds} 1 0` }" :data-testid="`shoot-shot-${s.index}`">
        <span class="gv-pic !h-[190px]" :class="s.step === 'done' || s.step === 'needs' ? '' : 'opacity-40'">
          <img v-if="s.frame_url || image(s)" :src="buildAuthorizedAssetUrl(s.frame_url || image(s))" alt="" />
        </span>
        <span class="gv-bar" :data-fill="fill(s)" />
        <span><strong class="block font-semibold">{{ shotName(s) }}</strong>{{ labels[s.step] }}</span>
      </div>
    </div>

    <section v-for="s in asking" :key="s.index" class="gv-ask" :data-testid="`ask-${s.index}`" :aria-label="tx('第 {0} 镜', [s.index + 1])">
      <div class="gv-pair">
        <figure>
          <span class="gv-pic"><img v-if="image(s)" :src="buildAuthorizedAssetUrl(image(s))" :alt="tx('你的商品图')" /></span>
          <figcaption>{{ tx("你的商品图") }}</figcaption>
        </figure>
        <figure v-if="lastTake(s)">
          <span class="gv-pic"><video :src="buildAuthorizedAssetUrl(lastTake(s).url)" muted loop autoplay playsinline controls /></span>
          <figcaption>{{ tx("拍出来的") }}</figcaption>
        </figure>
      </div>
      <div class="flex-1 basis-[420px] min-w-0 flex flex-col justify-between gap-4">
        <div>
          <h2>{{ tx("第 {0} 镜，{1}", [s.index + 1, reasons[s.needs] ?? ""]) }}</h2>
          <p class="mt-1.5 text-base max-w-[60ch]">
            <template v-if="s.needs_note">{{ txServer(s.needs_note) }} · </template>{{ tx("这一镜不会自己重拍，你来定。") }}
          </p>
        </div>
        <div class="gv-options">
          <button v-if="s.ai_price !== null" type="button" class="gv-option" data-testid="ask-retake" :disabled="busy || raised(s) > plan.max_budget" @click="retake(s)">
            <strong><span>{{ tx("重拍这一镜") }}</span><span>¥{{ s.ai_price.toFixed(2) }}</span></strong>
            {{ needsRaise(s) ? tx("同时把上限提高到 ¥{0}", [raised(s)]) : tx("只重拍一次，其他镜头不动") }}
          </button>
          <button type="button" class="gv-option" data-testid="ask-local" :disabled="busy" @click="emit('decide', s.index, { action: 'local' })">
            <strong><span>{{ tx("改用商品图慢推") }}</span><span>¥0</span></strong>{{ tx("商品一定不走样，画面简单一些") }}
          </button>
          <button v-if="lastTake(s)" type="button" class="gv-option" data-testid="ask-use" :disabled="busy" @click="emit('decide', s.index, { action: 'use', take: lastTake(s).take })">
            <strong><span>{{ tx("就用这条") }}</span><span>¥0</span></strong>{{ tx("看过了，觉得可以") }}
          </button>
        </div>
        <label class="self-start underline underline-offset-4 cursor-pointer focus-within:outline focus-within:outline-2">
          {{ tx("或者换成我自己拍的视频") }}
          <input type="file" class="sr-only" :accept="FOOTAGE_ACCEPT" :disabled="busy" @change="pick($event, s.index)" />
        </label>
      </div>
    </section>

    <div class="flex flex-wrap items-center gap-x-8 gap-y-4 border-t border-neutral-900 pt-5">
      <div class="flex-1 basis-[320px] space-y-2 text-base">
        <div class="flex justify-between gap-4">
          <span>{{ tx("已花 ¥{0}，还要花约 ¥{1}", [plan.spent.toFixed(2), plan.to_spend.toFixed(2)]) }}</span>
          <span>{{ tx("最多 ¥{0}", [plan.budget.toFixed(0)]) }}</span>
        </div>
        <div class="gv-money"><span data-fill="ai" :style="{ width: width(plan.spent) }" /><span data-fill="ai" :style="{ width: width(plan.to_spend) }" /></div>
      </div>
      <button v-if="plan.can_continue" type="button" class="gv-btn gv-main" data-testid="shoot-continue" :disabled="busy" @click="emit('proceed')">{{ tx("接着做") }}</button>
    </div>
  </section>
</template>
