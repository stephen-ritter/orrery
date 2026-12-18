<script setup lang="ts">
import { toRef } from 'vue'
import { useImageUrl } from '@/api/images'

const props = defineProps<{ src: string | null }>()
const shown = useImageUrl(toRef(props, 'src'))
</script>

<template>
  <img v-if="shown" :src="shown" />
</template>
