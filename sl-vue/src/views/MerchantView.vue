<script setup lang="ts">
import { useAuthStore } from "@/stores/auth";
import MerchantSpace from "@/components/merchant/MerchantSpace.vue";

const auth = useAuthStore();
</script>

<template>
  <!-- A workspace or operator change destroys the previous editor and its drafts. -->
  <MerchantSpace v-if="auth.merchantAccess && auth.me?.user_id"
    :key="JSON.stringify([auth.me.workspace.id, auth.me.user_id])"
    :workspace="auth.me.workspace" :actor="auth.me.user_id" />
</template>
