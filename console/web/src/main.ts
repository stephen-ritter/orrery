import { createPinia } from 'pinia'
import { createApp } from 'vue'
import App from './App.vue'
import { router } from './router'
import { session } from './auth/session'
import './styles/main.css'

const stored = localStorage.getItem('orrery-console-theme')
document.documentElement.dataset.theme = stored === 'light' ? 'light' : 'dark'

// Sign-in finishes before the app mounts, so every request carries the token.
void session.start().then(
  (ready) => {
    if (ready) createApp(App).use(createPinia()).use(router).mount('#app')
  },
  (err: unknown) => {
    document.body.textContent = `Sign-in failed: ${err instanceof Error ? err.message : String(err)}`
  },
)
