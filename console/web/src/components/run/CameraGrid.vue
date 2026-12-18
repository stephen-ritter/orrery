<script setup lang="ts">
import { Camera, ImageOff } from 'lucide-vue-next'
import ApiImage from '@/components/ui/ApiImage.vue'

export interface CameraTile {
  id: string
  label: string
  count: number
  latest: string | null
}

defineProps<{ cameras: CameraTile[]; urlFor: (name: string) => string; live?: boolean }>()
const emit = defineEmits<{ open: [camera: string] }>()
</script>

<template>
  <div class="grid">
    <button v-for="c in cameras" :key="c.id" class="tile card" :disabled="!c.latest" @click="emit('open', c.id)">
      <div class="frame">
        <ApiImage v-if="c.latest" :src="urlFor(c.latest)" :alt="`Latest frame from ${c.label}`" decoding="async" />
        <div v-else class="placeholder">
          <ImageOff />
          <span>{{ live ? 'waiting for the first frame' : 'no frames' }}</span>
        </div>
        <span v-if="live && c.latest" class="live"><span class="dot pulse" />live</span>
      </div>
      <div class="caption">
        <Camera />
        <span class="mono">{{ c.label }}</span>
        <span class="faint count">{{ c.count }} frame{{ c.count === 1 ? '' : 's' }}</span>
      </div>
    </button>
  </div>
</template>

<style scoped>
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: var(--space-3);
}
.tile {
  display: flex;
  flex-direction: column;
  padding: 0;
  overflow: hidden;
  color: var(--text);
  font: inherit;
  text-align: left;
  cursor: zoom-in;
}
.tile:disabled {
  cursor: default;
}
.tile:not(:disabled):hover {
  border-color: var(--accent);
}
.frame {
  position: relative;
  aspect-ratio: 1;
  background: #000;
  display: grid;
  place-items: center;
}
.frame img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  image-rendering: pixelated;
}
.placeholder {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-2);
  color: var(--text-faint);
  font-size: 12px;
}
.placeholder svg {
  width: 24px;
  height: 24px;
}
.live {
  position: absolute;
  top: 8px;
  left: 8px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(0, 0, 0, 0.6);
  color: var(--teal);
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
}
.caption {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-3);
  font-size: 13px;
}
.caption svg {
  width: 14px;
  height: 14px;
  color: var(--teal);
}
.count {
  margin-left: auto;
  font-size: 12px;
}
</style>
