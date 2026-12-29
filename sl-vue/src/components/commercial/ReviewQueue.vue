<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { setCommentStatus, type Handling, type ReviewNote, type Span, type Version } from "@/api/commercial";
import { tx } from "@/i18n";
import { reviewDate, when } from "@/review/notes";
import { handlingNames, problem, spanLabel } from "./labels";

const props = defineProps<{ source: Version }>();
const emit = defineEmits<{ focusNote: [note: ReviewNote, span: Span | undefined, edit: boolean] }>();
const items = computed(() => props.source.reviews!.flatMap(round =>
  round.feedback!.comments.map((note, index) => ({ key: round.id + "." + index, note, index, round }))));
const linked = useRouter().currentRoute?.value.query.note;
const key = ref(items.value.find(item => item.key === linked)?.key ?? items.value[0].key);
const position = computed(() => Math.max(0, items.value.findIndex(item => item.key === key.value)));
const current = computed(() => items.value[position.value]);
const target = ref(0);
const changes = ref<Record<string, Handling["status"]>>({});
watch(() => props.source, () => { changes.value = {}; });
const status = (item: typeof current.value) =>
  changes.value[item.key] ?? item.round.feedback!.handling?.[item.index]?.status ?? "pending";
const busy = ref(false);
const error = ref("");

function focus(i = 0, edit = false) {
  target.value = i;
  const note = current.value.note;
  emit("focusNote", note, note.spans[i], edit);
}
function choose(id: string) {
  error.value = "";
  key.value = id;
  focus();
}
onMounted(async () => {
  await nextTick();
  if (linked === key.value) focus();
});
async function mark(event: Event) {
  const select = event.target as HTMLSelectElement;
  const item = current.value;
  const value = select.value as Handling["status"];
  select.value = status(item);
  busy.value = true;
  error.value = "";
  try {
    const saved = await setCommentStatus(props.source.order_id, item.round.id, item.index, value);
    changes.value[item.key] = saved.status;
  } catch (e) { error.value = problem(e).message; }
  finally { busy.value = false; }
}
</script>

<template>
  <section class="queue bg-white border border-neutral-200 px-4 py-3 space-y-2" data-testid="review-queue">
    <div class="flex flex-wrap gap-2 items-center">
      <strong>{{ tx("客户批注") }} · {{ position + 1 }} / {{ items.length }}</strong>
      <button :aria-label="tx('上一条批注')" :disabled="!position" @click="choose(items[position-1].key)">←</button>
      <select :value="current.key" class="min-w-0 flex-1 basis-40" :aria-label="tx('选择批注')" data-testid="note-list"
        @change="choose(($event.target as HTMLSelectElement).value)">
        <option v-for="item in items" :key="item.key" :value="item.key">
          V{{ item.round.version }} · {{ handlingNames[status(item)] }} · {{ when(item.note) }} · {{ item.note.text.slice(0, 50) }}
        </option>
      </select>
      <button :aria-label="tx('下一条批注')" data-testid="next-note" :disabled="position+1 === items.length"
        @click="choose(items[position+1].key)">→</button>
      <label>{{ tx("处理状态") }}
        <select :value="status(current)" :class="{ resolved: status(current) === 'done' }" :disabled="busy" @change="mark" data-testid="note-status">
          <option v-for="(label, id) in handlingNames" :key="id" :value="id">{{ label }}</option>
        </select>
      </label>
    </div>
    <p class="whitespace-pre-wrap max-h-28 overflow-auto font-medium">{{ current.note.text }}</p>
    <div class="flex flex-wrap items-center gap-2 text-xs">
      <span>V{{ current.round.version }} · {{ current.round.reviewer }} · {{ reviewDate(current.round.feedback!.submitted_at) }} · {{ tx(current.note.category) }}</span>
      <button v-if="current.note.start_ms !== null" class="font-mono" data-testid="note-time" @click="focus()">{{ when(current.note) }} ▶</button>
      <span v-else>{{ tx("整片") }}</span>
      <button v-for="(span, i) in current.note.spans" :key="i" :aria-pressed="target === i"
        data-testid="note-span" @click="focus(i)">{{ spanLabel(span) }}</button>
      <span class="ml-auto text-neutral-500">{{ tx("标记状态不会保存剪辑或确认交付。") }}</span>
      <button v-if="source.editor?.editable" class="edit" data-testid="edit-note" @click="focus(target,true)">{{ tx("按此条修改") }}</button>
    </div>
    <p v-if="error" role="alert" class="text-amber-700">{{ error }}</p>
  </section>
</template>

<style scoped>
.queue { border-left:3px solid var(--color-gold-700,#957238) }
button, select { padding:5px 9px; border:1px solid #978a6855; border-radius:4px }
button:disabled { opacity:.4 }
button[aria-pressed=true] { @apply border-gold-700 text-gold-700 }
.resolved { border-color:#3c9676; font-weight:600 }
.edit { @apply bg-gold-700 text-white }
</style>
