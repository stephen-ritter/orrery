<script setup lang="ts">
// The last look before a plan's burns go to the live run.
import { Rocket } from 'lucide-vue-next'
import type { Prediction } from '@/api/types'
import Modal from '@/components/ui/Modal.vue'
import PlanCautions from './PlanCautions.vue'

defineProps<{ open: boolean; plan: Prediction | null; flying: Prediction | null }>()
defineEmits<{ close: []; fly: [] }>()
</script>

<template>
  <Modal :open="open" :title="`Fly ${plan?.id ?? ''} on the live run`" @close="$emit('close')">
    <p>
      At each burn's time the ground arms propulsion and sends <span class="mono">FCS_BURN</span> to the vehicle:
      the plan's Δv along the body axis it points at that moment, at the force its thrusters give along it. The
      flight software flies the burn; contact, limits and attitude decide what it delivers.
    </p>
    <PlanCautions :plan="plan" />
    <p v-if="flying" class="error-text">{{ flying.id }} is flying; withdraw it first.</p>
    <template #footer>
      <button class="btn" @click="$emit('close')">Cancel</button>
      <button class="btn btn-primary" :disabled="!!flying" @click="$emit('fly')"><Rocket />Fly it</button>
    </template>
  </Modal>
</template>

<style scoped>
.error-text {
  color: var(--danger);
}
</style>
