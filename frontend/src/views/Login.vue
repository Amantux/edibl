<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { api, setToken } from '../api'
const router = useRouter()
const mode = ref('login')
const form = ref({ name: '', email: '', password: '' })
// The first account on a standalone install needs the code from the server's log.
const codeRequired = ref(false)
const setupCode = ref('')
const error = ref('')
const busy = ref(false)

async function checkCode() {
  // If this fails, the server's answer to the registration still explains it.
  try { codeRequired.value = (await api.get('/users/register/status')).setupCodeRequired } catch { /* see above */ }
}

function toggleMode() {
  error.value = ''
  mode.value = mode.value === 'login' ? 'register' : 'login'
  if (mode.value === 'register') checkCode()
}

async function submit() {
  error.value = ''; busy.value = true
  try {
    if (mode.value === 'register') {
      try {
        await api.post('/users/register', codeRequired.value
          ? { ...form.value, setupCode: setupCode.value } : form.value)
      } catch (e) { await checkCode(); throw e }
    }
    const res = await api.post('/users/login', { email: form.value.email, password: form.value.password })
    setToken(res.token)
    router.push('/')
  } catch (e) { error.value = e.message } finally { busy.value = false }
}
</script>

<template>
  <div style="display:grid;place-items:center;min-height:100vh;padding:20px">
    <form class="card" style="width:380px;max-width:100%" @submit.prevent="submit">
      <div class="brand" style="justify-content:center;padding-bottom:12px"><span class="logo" aria-hidden="true">🥑</span> Edibl</div>
      <p class="muted" style="text-align:center;margin-top:0">Your kitchen's real inventory.</p>
      <label v-if="mode==='register'" class="field"><span>Name</span><input v-model="form.name" autocomplete="name" /></label>
      <label class="field"><span>Email</span><input type="email" required v-model="form.email" autocomplete="email" /></label>
      <label class="field"><span>Password</span><input type="password" required v-model="form.password"
        :autocomplete="mode==='register' ? 'new-password' : 'current-password'" /></label>
      <label v-if="mode==='register' && codeRequired" class="field"><span>Setup code</span>
        <input v-model="setupCode" required autocomplete="off" autocapitalize="characters" spellcheck="false"
          aria-describedby="setup-code-help" />
        <small id="setup-code-help" class="muted" style="display:block;margin-top:4px">The first account manages this Edibl.
          Find the code in the container log (<code>docker compose logs edibl</code>), or in the file
          <code>.setup_code</code> in the data directory (<code>/data</code> in the Docker image).</small></label>
      <p v-if="error" role="alert" style="color:var(--danger);font-size:.85rem">{{ error }}</p>
      <button type="submit" style="width:100%" :disabled="busy">
        {{ busy ? 'Please wait…' : (mode==='register' ? 'Create account' : 'Sign in') }}</button>
      <p class="muted" style="text-align:center;margin-bottom:0;font-size:.85rem;margin-top:12px">
        <button type="button" class="linkbtn" @click="toggleMode">
          {{ mode==='login' ? 'Need an account? Register' : 'Have an account? Sign in' }}</button></p>
    </form>
  </div>
</template>
