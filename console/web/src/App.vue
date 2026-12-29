<script setup lang="ts">
import { Box, Boxes, Cable, ClipboardList, LogOut, Moon, Package, PlaneTakeoff, Server, Sun, UserRound } from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import { RouterLink, RouterView } from 'vue-router'
import { api } from '@/api/client'
import ToastHost from '@/components/ui/ToastHost.vue'
import { useRunsStore } from '@/stores/runs'
import { statusLabel } from '@/components/run/status'
import { session, sessionState, type Role } from '@/auth/session'

const runs = useRunsStore()
const version = ref('')
const theme = ref(document.documentElement.dataset.theme ?? 'dark')

function toggleTheme(): void {
  theme.value = theme.value === 'dark' ? 'light' : 'dark'
  document.documentElement.dataset.theme = theme.value
  localStorage.setItem('orrery-console-theme', theme.value)
}

onMounted(() => {
  if (sessionState.refused) return
  void api.version().then((v) => (version.value = v.version)).catch(() => undefined)
  if (!session.can('observer')) return
  runs.follow()
  void runs.refresh().catch(() => undefined)
})

const items: { to: string; label: string; icon: unknown; role?: Role }[] = [
  { to: '/scenarios', label: 'Scenarios', icon: Boxes, role: 'author' },
  { to: '/models', label: 'Models', icon: Box, role: 'author' },
  { to: '/packs', label: 'Packs', icon: Package, role: 'author' },
  { to: '/runs', label: 'Runs', icon: PlaneTakeoff, role: 'observer' },
  { to: '/mine', label: 'My runs', icon: ClipboardList, role: 'trainee' },
  { to: '/ports', label: 'Ports', icon: Cable, role: 'observer' },
  { to: '/system', label: 'System', icon: Server, role: 'observer' },
]
const nav = computed(() => items.filter((item) => !item.role || session.can(item.role)))
const who = computed(() => `${sessionState.actor ?? 'signed in'}: ${sessionState.roles.join(', ') || 'no role'}`)
</script>

<template>
  <div class="shell">
    <nav class="rail" aria-label="Main">
      <RouterLink to="/" class="brand" aria-label="orrery console home">
        <svg viewBox="0 0 32 32" aria-hidden="true">
          <circle cx="16" cy="16" r="5" fill="var(--accent)" />
          <ellipse
            cx="16"
            cy="16"
            rx="13"
            ry="6"
            fill="none"
            stroke="var(--accent)"
            stroke-width="2"
            transform="rotate(-25 16 16)"
          />
          <circle cx="27" cy="11" r="2.5" fill="var(--teal)" />
        </svg>
      </RouterLink>
      <RouterLink v-for="item in nav" :key="item.to" :to="item.to" class="rail-link">
        <component :is="item.icon" />
        <span>{{ item.label }}</span>
      </RouterLink>
      <div class="rail-spacer" />
      <RouterLink
        v-if="runs.live.length === 1"
        :to="`/runs/${runs.live[0].id}`"
        class="rail-live"
        :title="`${runs.live[0].stem}: ${statusLabel(runs.live[0].status)}`"
      >
        <span class="dot pulse" />
        <span>{{ statusLabel(runs.live[0].status) }}</span>
      </RouterLink>
      <RouterLink
        v-else-if="runs.live.length > 1"
        to="/runs"
        class="rail-live"
        :title="runs.live.map((r) => `${r.stem}: ${statusLabel(r.status)}`).join('\n')"
      >
        <span class="dot pulse" />
        <span>{{ runs.live.length }} live</span>
      </RouterLink>
      <div v-if="sessionState.enabled" class="rail-link rail-user" :title="who" tabindex="0" :aria-label="who">
        <UserRound />
        <span>{{ sessionState.actor?.split(' via ')[0] }}</span>
      </div>
      <button
        v-if="sessionState.enabled"
        class="rail-link rail-button"
        aria-label="Sign out"
        title="Sign out"
        @click="session.signOut()"
      >
        <LogOut />
      </button>
      <button class="rail-link rail-button" :aria-label="`Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`" @click="toggleTheme">
        <Sun v-if="theme === 'dark'" />
        <Moon v-else />
      </button>
      <span v-if="version" class="rail-version" :title="`orrery ${version}`">{{ version }}</span>
    </nav>
    <main class="main">
      <section v-if="sessionState.refused" class="refused card" role="alert">
        <h1>No access to the orrery console</h1>
        <p>{{ sessionState.refused }}</p>
        <p class="faint">Ask your administrator for an orrery role, then sign in again.</p>
        <button class="btn" @click="session.signOut()"><LogOut />Sign out</button>
      </section>
      <RouterView v-else />
    </main>
    <ToastHost />
  </div>
</template>

<style scoped>
.rail-user span {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.refused {
  max-width: 36rem;
  margin: var(--space-6, 3rem) auto;
  padding: var(--space-4, 1.5rem);
}
.shell {
  display: grid;
  grid-template-columns: var(--rail-width) 1fr;
  height: 100%;
}
.rail {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-1);
  padding: var(--space-3) 0;
  background: var(--bg-elevated);
  border-right: 1px solid var(--border);
}
.brand {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  margin-bottom: var(--space-3);
}
.brand svg {
  width: 30px;
  height: 30px;
}
.rail-link {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 3px;
  width: 56px;
  padding: var(--space-2) 0;
  border-radius: var(--radius);
  color: var(--text-faint);
  font-size: 10.5px;
  font-weight: 500;
  transition:
    color var(--transition),
    background var(--transition);
}
.rail-link svg {
  width: 20px;
  height: 20px;
}
.rail-link:hover {
  color: var(--text);
  background: var(--surface-hover);
}
.rail-link.router-link-active {
  color: var(--accent-strong);
  background: var(--accent-soft);
}
.rail-version {
  max-width: 100%;
  padding: 0 var(--space-1);
  color: var(--text-faint);
  font-size: 10px;
  line-height: 1.3;
  overflow-wrap: anywhere;
  text-align: center;
}
.rail-button {
  border: none;
  background: none;
  cursor: pointer;
}
.rail-spacer {
  flex: 1;
}
.rail-live {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  width: 56px;
  padding: var(--space-2) 0;
  margin-bottom: var(--space-2);
  border-radius: var(--radius);
  background: var(--teal-soft);
  color: var(--teal);
  font-size: 10px;
  font-weight: 600;
  text-transform: capitalize;
}
.main {
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}
@media (max-width: 760px) {
  .shell {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr) auto;
  }
  .rail {
    order: 2;
    flex-direction: row;
    justify-content: space-around;
    padding: var(--space-1) var(--space-2);
    padding-bottom: max(var(--space-1), env(safe-area-inset-bottom));
    border-right: none;
    border-top: 1px solid var(--border);
  }
  .brand,
  .rail-version,
  .rail-spacer {
    display: none;
  }
  .rail-live {
    margin-bottom: 0;
  }
}
</style>
