<script setup lang="ts">
import { useAuthStore } from "@/stores/auth";
import FrozenCanvas from "@/components/commercial/FrozenCanvas.vue";

defineProps<{ id: string }>();
const auth = useAuthStore();
</script>

<template>
  <FrozenCanvas v-if="auth.commercialCanvas && auth.me?.user_id"
    :key="JSON.stringify([auth.me.workspace.id, auth.me.user_id, id])"
    :id="id" :scope="{ workspace_id: auth.me.workspace.id, actor_id: auth.me.user_id }" />
</template>
