<script setup lang="ts">
/** 卖点价格卡的内容：新建页和成片页共用。AI 只起草，内容以这里填的为准。 */
import { tx } from "@/i18n";
import { computed, ref } from "vue";
import { extractApiError } from "@/api/webApi";
import { draftOfferPoints } from "@/api/ecomApi";
import { editableCard, type OfferCard } from "@/types/ecom";

const props = defineProps<{ title: string; details: string; filmPrice: string; disabled?: boolean }>();
const card = defineModel<OfferCard>({ required: true });

// 正片最后一镜也印着价格，两处不一致会误导买家
const clash = computed(() => {
  const film = editableCard({ price: props.filmPrice }).price.trim();
  const own = card.value.price.trim();
  return film && own && film !== own && Number(film) !== Number(own) ? props.filmPrice : "";
});
const drafting = ref(false);
const drafted = ref(false);
const error = ref("");
const input = "w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm bg-white focus:border-blue-700 focus:outline-none";

async function draft(): Promise<void> {
  drafting.value = true;
  error.value = "";
  try {
    const got = await draftOfferPoints(props.title.trim(), props.details.trim());
    card.value.points = [0, 1, 2].map((i) => got.points[i] ?? { key: "", text: "" });
    card.value.name = card.value.name || got.name;
    drafted.value = true;
  } catch (err) {
    error.value = extractApiError(err, tx("起草失败，请重试或自己填写"));
  } finally {
    drafting.value = false;
  }
}
</script>

<template>
  <fieldset :disabled="disabled || drafting" class="space-y-4" data-testid="offer-card-form">
    <div class="space-y-2">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-sm font-medium text-neutral-800">{{ tx("三条卖点") }}</span>
        <button
          type="button"
          data-testid="offer-draft"
          :disabled="!title.trim()"
          class="px-3 py-1.5 rounded-lg border border-neutral-300 text-xs text-neutral-700 hover:border-neutral-900 disabled:opacity-40"
          @click="draft"
        >
          {{ drafting ? tx("起草中...") : tx("让 AI 起草") }}
        </button>
      </div>
      <div v-for="(p, i) in card.points" :key="i" class="grid grid-cols-[2fr_3fr] gap-2">
        <input v-model="p.key" maxlength="8" :aria-label="tx('卖点 {0} 重点', [i + 1])" :placeholder="tx('重点，如 316 不锈钢')" :data-testid="`offer-key-${i}`" :class="input" />
        <input v-model="p.text" maxlength="12" :aria-label="tx('卖点 {0} 说明', [i + 1])" :placeholder="tx('好处，如 装热水也放心')" :data-testid="`offer-text-${i}`" :class="input" />
      </div>
      <p v-if="error" class="text-xs text-rose-600" role="alert">{{ error }}</p>
      <p v-else-if="drafted" class="text-xs text-amber-700">{{ tx("这是 AI 根据商品详情起草的，请逐条核对后再用。") }}</p>
    </div>
    <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
      <label class="block space-y-1.5">
        <span class="text-xs text-neutral-600">{{ tx("卡片上的价格（只填数字）") }}</span>
        <input v-model="card.price" maxlength="10" inputmode="decimal" placeholder="199" data-testid="offer-price" :class="input" />
      </label>
      <label class="block space-y-1.5">
        <span class="text-xs text-neutral-600">{{ tx("价格上方小字") }}</span>
        <input v-model="card.note" maxlength="20" :placeholder="tx('到手价 / 限时')" :class="input" />
      </label>
      <label class="block space-y-1.5">
        <span class="text-xs text-neutral-600">{{ tx("商品短名（留空用 AI 识别的名字）") }}</span>
        <input v-model="card.name" maxlength="16" data-testid="offer-name" :class="input" />
      </label>
      <label class="block space-y-1.5">
        <span class="text-xs text-neutral-600">{{ tx("按钮文案") }}</span>
        <input v-model="card.cta" maxlength="20" :placeholder="tx('点击下方小黄车')" :class="input" />
      </label>
    </div>
    <p v-if="clash" class="text-xs text-rose-600" data-testid="offer-price-clash">
      {{ tx("正片最后一镜的价格牌写的是 {0}，和这里不一样，请确认。", [clash]) }}
    </p>
  </fieldset>
</template>
