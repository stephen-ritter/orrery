import { createPinia } from 'pinia'
import { createApp } from 'vue'
import { session } from './auth/session'
import './styles/main.css'

const stored = localStorage.getItem('orrery-console-theme')
document.documentElement.dataset.theme = stored === 'light' ? 'light' : 'dark'

// Sign-in finishes before the app and its router load: the router reads the address the
// sign-in callback leaves, and every request carries the token.
void session.start().then(
  async (ready) => {
    if (!ready) return
    const [{ default: App }, { router }] = await Promise.all([import('./App.vue'), import('./router')])
    createApp(App).use(createPinia()).use(router).mount('#app')
  },
  (err: unknown) => {
    document.body.textContent = `Sign-in failed: ${err instanceof Error ? err.message : String(err)}`
  },
)
