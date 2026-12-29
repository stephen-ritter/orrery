<script setup lang="ts">
// The last look before a plan's burns go to the live run.
import { Rocket } from 'lucide-vue-next'
import { computed } from 'vue'
import type { Prediction } from '@/api/types'
import Modal from '@/components/ui/Modal.vue'
import { navigationLines } from '@/globe/route'

const props = defineProps<{ open: boolean; plan: Prediction | null; flying: Prediction | null }>()
defineEmits<{ close: []; fly: [] }>()
const route = computed(() => props.plan?.summary?.route ?? null)
/** The goals that the ground's navigation is too coarse for. */
const coarse = computed(() => (route.value ? navigationLines(route.value) : []))
</script>

<template>
  <Modal :open="open" :title="`Fly ${plan?.id ?? ''} on the live run`" @close="$emit('close')">
    <p>
      At each burn's time the ground arms propulsion and sends <span class="mono">FCS_BURN</span> to the vehicle:
      the plan's Δv along the body axis it points at that moment, at the force its thrusters give along it. The
      flight software flies the burn; contact, limits and attitude decide what it delivers.
    </p>
    <p v-for="line in coarse" :key="line" class="warn">{{ line }}</p>
    <p v-if="route?.corrections?.length">
      Legs with corrections have their burns sized when they are due, from what the ground knows then, so they will
      differ from the plan's. Each is held to the approach rules and to a limit on how far it may differ.
    </p>
    <p v-if="route?.stages.some((s) => s > 0)">Burns after a go/no-go are sent only once you call a go at that hold.</p>
    <p v-if="route && !route.met" class="error-text">This route does not meet every goal in its copy.</p>
    <p v-if="plan?.summary?.safety?.violations.length" class="error-text">This plan breaks the approach rules in its copy.</p>
    <p v-if="flying" class="error-text">{{ flying.id }} is flying; withdraw it first.</p>
    <template #footer>
      <button class="btn" @click="$emit('close')">Cancel</button>
      <button class="btn btn-primary" :disabled="!!flying" @click="$emit('fly')"><Rocket />Fly it</button>
    </template>
  </Modal>
</template>

<style scoped>
.warn {
  color: var(--warning);
}
.error-text {
  color: var(--danger);
}
</style>
