<script setup lang="ts">
import { ChevronLeft, ChevronRight, Download, Pause, Play, Radio, X } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Frame } from '@/api/types'
import { prefetchImage, useImageUrl } from '@/api/images'

const props = defineProps<{
  title: string
  frames: Frame[]
  urlFor: (name: string) => string
  live?: boolean
}>()
const emit = defineEmits<{ close: [] }>()

const index = ref(Math.max(0, props.frames.length - 1))
const playing = ref(false)
const following = ref(!!props.live)
const fps = ref(8)
let timer: number | undefined

const frame = computed<Frame | undefined>(() => props.frames[index.value])
const shown = useImageUrl(computed(() => (frame.value ? props.urlFor(frame.value.name) : null)))
const position = computed(() => {
  if (!frame.value) return ''
  const n = `${index.value + 1} / ${props.frames.length}`
  return frame.value.sim_time !== null ? `${n} · t = ${frame.value.sim_time.toFixed(1)} s` : n
})

watch(
  () => props.frames.length,
  (n, before) => {
    if ((following.value || before === 0) && n) index.value = n - 1
    else if (index.value >= n) index.value = Math.max(0, n - 1)
  },
)

function go(delta: number): void {
  following.value = false
  const n = props.frames.length
  if (!n) return
  index.value = (index.value + delta + n) % n
}

function toggle(): void {
  playing.value = !playing.value
  following.value = false
}

watch([playing, fps], () => {
  window.clearInterval(timer)
  if (playing.value) timer = window.setInterval(() => {
    const n = props.frames.length
    if (n) index.value = (index.value + 1) % n
  }, 1000 / fps.value)
})

function onKey(event: KeyboardEvent): void {
  if (event.key === 'Escape') emit('close')
  else if (event.key === 'ArrowLeft') go(-1)
  else if (event.key === 'ArrowRight') go(1)
  else if (event.key === ' ') {
    event.preventDefault()
    toggle()
  }
}

// Neighbouring frames are fetched ahead so playback does not stall on the network.
watch(index, (i) => {
  for (const j of [i + 1, i + 2]) {
    const next = props.frames[j]
    if (next) prefetchImage(props.urlFor(next.name))
  }
})

onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  window.clearInterval(timer)
})
</script>

<template>
  <Teleport to="body">
    <div class="viewer" role="dialog" aria-modal="true" :aria-label="title">
      <header>
        <h2 class="mono">{{ title }}</h2>
        <span class="faint pos">{{ position }}</span>
        <button
          v-if="live"
          class="btn btn-sm"
          :class="{ 'btn-primary': following }"
          :aria-pressed="following"
          @click="following = !following; following && (index = frames.length - 1)"
        >
          <Radio />Follow latest
        </button>
        <a v-if="frame && shown" class="btn btn-sm" :href="shown" :download="frame.name.replace('/', '_')">
          <Download />PNG
        </a>
        <button class="btn btn-ghost btn-icon" aria-label="Close" @click="emit('close')"><X /></button>
      </header>
      <div class="stage">
        <button class="nav left" aria-label="Previous frame" @click="go(-1)"><ChevronLeft /></button>
        <img v-if="frame && shown" :src="shown" :alt="`${title} frame ${index + 1}`" />
        <button class="nav right" aria-label="Next frame" @click="go(1)"><ChevronRight /></button>
      </div>
      <footer>
        <button class="btn btn-icon" :aria-label="playing ? 'Pause' : 'Play'" @click="toggle">
          <Pause v-if="playing" />
          <Play v-else />
        </button>
        <input
          v-model.number="index"
          class="scrub"
          type="range"
          min="0"
          :max="Math.max(0, frames.length - 1)"
          aria-label="Frame"
          @input="following = false"
        />
        <select v-model.number="fps" class="select fps" aria-label="Playback speed">
          <option :value="2">2 fps</option>
          <option :value="8">8 fps</option>
          <option :value="24">24 fps</option>
        </select>
      </footer>
    </div>
  </Teleport>
</template>

<style scoped>
.viewer {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: flex;
  flex-direction: column;
  background: #05070b;
  color: #e7eaf2;
}
header,
footer {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-3) var(--space-5);
}
header h2 {
  font-size: 15px;
}
.pos {
  margin-right: auto;
  font-variant-numeric: tabular-nums;
}
.stage {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 64px 1fr 64px;
  align-items: center;
}
.stage img {
  justify-self: center;
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
  image-rendering: pixelated;
}
.nav {
  height: 100%;
  border: none;
  background: none;
  color: #9aa3b8;
  cursor: pointer;
}
.nav:hover {
  color: #fff;
}
.nav svg {
  width: 30px;
  height: 30px;
}
.scrub {
  flex: 1;
  accent-color: var(--accent);
}
.fps {
  width: 100px;
}
</style>
