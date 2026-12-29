import { createElement as h, useEffect, useRef, useState } from 'react'
import { Button, Input, gatewayActivationEpoch, host, useGatewayActivationEpoch, useValue } from '@hermes/plugin-sdk'

const namePattern = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$/
const envPattern = /^[a-zA-Z_][a-zA-Z0-9_]*$/
const muted = { color: 'var(--ui-text-secondary)', fontSize: 13, lineHeight: 1.5 }
const bar = { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 10 }
const stack = { display: 'grid', gap: 14, minWidth: 0 }
const columns = { ...stack, gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 240px), 1fr))' }
const warning = { color: 'var(--ui-red)', fontSize: 13 }
const credentials = ['bearer_env', 'signing_env']

function suggestion(agent, field) {
  if (!agent) return ''
  const prefix = agent.toUpperCase().replace(/[^A-Z0-9_]/g, '_').replace(/^(?=\d)/, '_')
  return prefix + (field === 'bearer_env' ? '_A2A_BEARER' : '_A2A_SIGNING_SECRET')
}

function draft({ agent = '', url = '', callback_url = '', bearer_env, signing_env, route }, id) {
  return {
    id, agent, url,
    callback_url: callback_url || (route ? '/webhooks/' + route : ''),
    bearer_env: bearer_env || suggestion(agent, 'bearer_env'),
    signing_env: signing_env || suggestion(agent, 'signing_env')
  }
}

function payload(rows) {
  return rows.map(({ agent, url, callback_url, bearer_env, signing_env }) =>
    ({ agent, url, callback_url, bearer_env, signing_env }))
}

function parseUrl(value) {
  if (/[\s\\?#$%@]/.test(value)) return
  try {
    const url = new URL(value)
    if (url.protocol === 'https:' || (url.protocol === 'http:' &&
        ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname))) return url
  } catch { /* Display the field error below. */ }
}

function routeOf(value) {
  return value.match(/^(?:https?:\/\/[^/]+)?\/webhooks\/([a-zA-Z0-9][a-zA-Z0-9_.-]{0,63})$/)?.[1]
}

function issue(rows, row, field) {
  const value = row[field]
  if (!value) return 'Required'
  if (field === 'agent') {
    if (!namePattern.test(value)) return 'Start with a letter or digit. Use up to 64 letters, digits, dots, underscores or hyphens.'
    if (rows.some(other => row !== other && other.agent === value)) return 'This name is already in use.'
  } else if (credentials.includes(field)) {
    if (!envPattern.test(value)) return 'Enter the variable name without $ or braces.'
    if (rows.some(other => credentials.some(key => (other !== row || field !== key) && other[key] === value))) {
      return 'Use a separate variable for each credential.'
    }
  } else if (!(field === 'callback_url' && value.startsWith('/webhooks/')) && !parseUrl(value)) {
    return 'Use HTTPS or loopback HTTP without credentials, query or fragment.'
  } else if (field === 'url') {
    if (!/^https?:\/\/[^/]+$/.test(value)) return 'Enter the origin without a path or trailing slash.'
  } else {
    const route = routeOf(value)
    if (!route) return 'End the URL with /webhooks/ followed by the route name.'
    if (rows.some(other => row !== other && routeOf(other.callback_url) === route)) {
      return 'Each agent needs a different webhook route, even across hosts.'
    }
  }
}

function Editor({ epoch, rest }) {
  const nextId = useRef(0)
  const [saved, setSaved] = useState(null)
  const [rows, setRows] = useState([])
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState('')
  const [reload, setReload] = useState(0)

  function load(data) {
    const initial = data.agents.map(agent => draft(agent, nextId.current++))
    setRows(initial)
    setSaved({ revision: data.revision, rows: initial })
  }

  useEffect(() => {
    let active = true
    setError('')
    rest('/agents').then(data => {
      if (active && epoch === gatewayActivationEpoch()) load(data)
    }).catch(err => {
      if (active) setError(err.message || 'Could not load agents.')
    })
    return () => { active = false }
  }, [epoch, reload, rest])

  const retry = h(Button, { type: 'button', variant: 'outline', disabled: saving,
    onClick: () => { setSaved(null); setNotice(''); setReload(reload + 1) }
  }, saved ? 'Discard and reload' : 'Retry')

  if (!saved) {
    return error
      ? h('div', { style: stack }, h('span', { role: 'alert' }, error),
          h('p', { style: muted }, 'Select the default profile and update both the Agent and Desktop UI components to 0.4.0.'), retry)
      : h('p', { role: 'status' }, 'Loading agents…')
  }

  const agents = payload(rows)
  const dirty = JSON.stringify(agents) !== JSON.stringify(payload(saved.rows))
  const invalid = rows.some(row => ['agent', 'url', 'callback_url', ...credentials].some(field => issue(rows, row, field)))
  const removing = saved.rows.some(old => old.url && !rows.some(row =>
    row.agent === old.agent && row.callback_url === old.callback_url && row.url === old.url))

  function edit(next) {
    setRows(next)
    setNotice('')
    setError('')
  }

  function update(row, key, value) {
    const next = { ...row, [key]: value }
    if (key === 'agent') {
      if (!row.callback_url || row.callback_url === '/webhooks/' + row.agent + '-result') {
        next.callback_url = value ? '/webhooks/' + value + '-result' : ''
      }
      for (const field of credentials) {
        if (row[field] === suggestion(row.agent, field)) next[field] = suggestion(value, field)
      }
    }
    edit(rows.map(item => item === row ? next : item))
  }

  async function save(event) {
    event.preventDefault()
    if (!dirty || invalid || saving || gatewayActivationEpoch() !== epoch) return
    setSaving(true)
    setError('')
    try {
      const result = await rest('/agents', { method: 'PUT', body: { revision: saved.revision, agents } })
      if (gatewayActivationEpoch() !== epoch) return
      if (JSON.stringify(payload(result.agents)) !== JSON.stringify(agents)) {
        throw new Error('The saved configuration changed. Reload to check it.')
      }
      load(result)
      setNotice('Saved. Restart the gateway to apply changes.')
    } catch (err) {
      setError(err.message || 'Could not save agents.')
    } finally {
      setSaving(false)
    }
  }

  function input(row, field, title, placeholder, detail) {
    const problem = issue(rows, row, field)
    const show = problem && row[field] !== ''
    const hint = 'a2a-' + row.id + '-' + field
    return h('label', { style: { ...stack, alignContent: 'start', gap: 6 } },
      h('span', { style: { fontSize: 13, fontWeight: 500 } }, title),
      h(Input, {
        value: row[field], placeholder, disabled: saving, autoFocus: row.fresh && field === 'agent',
        required: true, autoComplete: 'off', spellCheck: false,
        'aria-invalid': Boolean(show), 'aria-describedby': show || detail ? hint : undefined,
        onChange: event => update(row, field, event.target.value.trim())
      }),
      (show || detail) && h('span', { id: hint, style: show ? warning : muted }, show ? problem : detail)
    )
  }

  return h('form', { onSubmit: save, style: stack },
    h('div', { style: bar },
      h('h2', { style: { fontSize: 17, fontWeight: 600, marginRight: 'auto' } }, 'Async agents'),
      h(Button, { type: 'button', variant: 'outline', disabled: saving,
        onClick: () => edit([...rows, { ...draft({}, nextId.current++), fresh: true }])
      }, '+ Add agent')
    ),
    h('p', { style: muted }, 'Default profile · Enter the agent name and A2A URL. Each remote agent sends results to its own signed webhook.'),
    !rows.length && h('p', { style: { ...muted, padding: 20, textAlign: 'center', background: 'var(--ui-bg-card)', borderRadius: 10 } },
      'Add an agent to receive its results in the original chat.'),
    ...rows.map((row, i) => {
      const route = routeOf(row.callback_url)
      const example = (row.agent || 'researcher') + '-result'
      return h('section', {
        key: row.id, role: 'group', 'aria-label': 'Agent ' + (i + 1),
        style: { ...stack, background: 'var(--ui-bg-card)', borderRadius: 12, padding: 18 }
      },
        h('div', { style: bar },
          h('strong', { style: { marginRight: 'auto', overflowWrap: 'anywhere' } }, row.agent || 'New agent'),
          h(Button, { type: 'button', variant: 'ghost', disabled: saving,
            'aria-label': 'Remove ' + (row.agent || 'agent ' + (i + 1)),
            onClick: () => edit(rows.filter(item => item !== row))
          }, 'Remove')
        ),
        h('div', { style: columns },
          input(row, 'agent', 'Agent name', 'researcher'),
          input(row, 'url', 'A2A agent URL', 'https://agent.example.org')
        ),
        input(row, 'callback_url', 'Webhook callback URL', 'https://gateway.example.org/webhooks/' + example,
          route && !row.callback_url.startsWith('/') ? 'Hermes receives /webhooks/' + route + '. Configure this URL on the remote agent.' :
            'Keep the path if the agent already knows where to call. You can also enter the full callback URL.'),
        h('details', { open: credentials.some(field => issue(rows, row, field) && row.agent) || undefined },
          h('summary', { style: { cursor: 'pointer', fontSize: 13, fontWeight: 500, padding: '4px 0' } }, 'Credential variables'),
          h('p', { style: muted }, 'Gateway environment variable names only. Keep secret values out of this form.'),
          h('div', { style: columns },
            input(row, 'bearer_env', 'Bearer token variable', 'RESEARCHER_A2A_BEARER'),
            input(row, 'signing_env', 'Signing secret variable', 'RESEARCHER_A2A_SIGNING_SECRET')
          )
        )
      )
    }),
    removing && h('p', { style: muted }, 'Saving replaces or removes the affected native peers and routes. Finish pending tasks first.'),
    rows.length > 0 && h('p', { style: muted }, 'Saving enables the webhook listener and the A2A and A2A Async tools for local chats. The gateway stays running.'),
    error && h('div', { style: bar }, h('p', { role: 'alert', style: warning }, error), retry),
    h('div', { style: { ...bar, justifyContent: 'flex-end' } },
      h('span', { role: 'status', style: { ...muted, marginRight: 'auto' } },
        notice || (invalid ? 'Complete each agent’s settings.' : dirty ? 'Unsaved changes' : '')),
      dirty && h(Button, { type: 'button', variant: 'ghost', disabled: saving, onClick: () => edit(saved.rows) }, 'Discard changes'),
      h(Button, { type: 'submit', disabled: !dirty || invalid || saving }, saving ? 'Saving…' : 'Save changes')
    )
  )
}

function Settings({ rest }) {
  const epoch = useGatewayActivationEpoch()
  const connected = useValue(host.state.gateway) === 'open'
  return connected ? h(Editor, { key: epoch, epoch, rest }) : h('p', { role: 'status' }, 'Connect to the Hermes gateway to edit agents.')
}

export default {
  id: 'hermes-a2a-async',
  name: 'A2A Async',
  register(ctx) {
    ctx.registerSettingsPage({ id: 'agents', title: 'A2A Async', icon: 'organization', render: () => h(Settings, { rest: ctx.rest }) })
  }
}
