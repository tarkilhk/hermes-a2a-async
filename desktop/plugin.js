import { createElement as h, useEffect, useRef, useState } from 'react'
import { Button, Input, gatewayActivationEpoch, host, useGatewayActivationEpoch, useValue } from '@hermes/plugin-sdk'

const muted = { color: 'var(--ui-text-secondary)', fontSize: 13, lineHeight: 1.5 }
const bar = { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 10 }
const stack = { display: 'grid', gap: 14, minWidth: 0 }
const columns = { ...stack, gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 240px), 1fr))' }
const card = { ...stack, background: 'var(--ui-bg-card)', borderRadius: 12, padding: 18 }
const warning = { color: 'var(--ui-red)', fontSize: 13 }

function tokenKey(name) {
  return name.toUpperCase().replace(/[.-]/g, '_').replace(/^(?=\d)/, '_')
}

function validOrigin(value, agent = false) {
  if (!/^https?:\/\/(?:[A-Za-z0-9._-]+|\[[0-9a-fA-F:]+\])(?::\d+)?$/.test(value)) return false
  try {
    const url = new URL(value)
    return url.port !== '0' && (!agent || url.protocol === 'https:' ||
      ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname) ||
      /^http:\/\/[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?:\d+$/i.test(value))
  } catch { return false }
}

function issue(rows, row, field) {
  const value = row[field]
  if (!value) return 'Required'
  if (field === 'agent') {
    if (!/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$/.test(value)) return 'Start with a letter or digit. Use up to 64 letters, digits, dots, underscores or hyphens.'
    if (rows.some(other => row !== other && tokenKey(other.agent) === tokenKey(value))) return 'Choose another name. These agents would share a secret.'
  } else if (!validOrigin(value, true)) return 'Use HTTPS or a local HTTP tunnel for the agent URL.'
}

function addresses(rows) {
  return rows.map(({ agent, url }) => ({ agent, url }))
}

function ConnectionTest({ row, original, rest, saving, valid }) {
  const [result, setResult] = useState(null)
  const current = result?.row === row ? result : null
  const savedSecret = row.has_secret && original?.url === row.url
  const needsSecret = !row.token && !savedSecret

  async function test() {
    setResult({ row, pending: true })
    const { agent, url, token } = row
    try {
      const { ok, message } = await rest('/agents/test', {
        method: 'POST', body: { agent, url, token }
      })
      setResult({ row, ok, message })
    } catch (err) {
      setResult({ row, ok: false, message: err.message || 'Connection test failed.' })
    }
  }

  return h('div', { style: { ...bar, flex: '1 1 240px' } },
    h(Button, { type: 'button', variant: 'outline',
      disabled: saving || !valid || needsSecret || current?.pending,
      onClick: test
    }, current?.pending ? 'Testing…' : 'Test connection'),
    h('span', { role: 'status', style: { ...muted, flex: '1 1 180px',
      ...(current?.ok === false ? warning : {}) } },
      current?.message || (valid && needsSecret ? 'Enter the shared secret to test this address.' : ''))
  )
}

function Editor({ epoch, rest }) {
  const nextId = useRef(0)
  const [saved, setSaved] = useState(null)
  const [base, setBase] = useState('')
  const [rows, setRows] = useState([])
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState('')
  const [reload, setReload] = useState(0)

  function load(data) {
    if (typeof data?.callback_base_url !== 'string' || !Array.isArray(data.agents) ||
        data.agents.some(row => typeof row.has_secret !== 'boolean')) {
      throw new Error('Update the agent component to match this editor.')
    }
    const initial = data.agents.map(agent => ({ ...agent, id: nextId.current++, token: '' }))
    setBase(data.callback_base_url)
    setRows(initial)
    setSaved({ revision: data.revision, base: data.callback_base_url, rows: initial })
  }

  useEffect(() => {
    let active = true
    rest('/agents').then(data => {
      if (active && epoch === gatewayActivationEpoch()) load(data)
    }).catch(err => {
      if (active) setError(err.message || 'Could not load agents.')
    })
    return () => { active = false }
  }, [epoch, reload, rest])

  const retry = h(Button, { type: 'button', variant: 'outline', disabled: saving,
    onClick: () => { setError(''); setSaved(null); setNotice(''); setReload(reload + 1) }
  }, saved ? 'Discard and reload' : 'Retry')
  if (!saved) {
    return error
      ? h('div', { style: stack }, h('span', { role: 'alert' }, error),
          h('p', { style: muted }, 'Select the default profile and update both Agent and Desktop UI components.'), retry)
      : h('p', { role: 'status' }, 'Loading agents…')
  }

  const agents = addresses(rows)
  const dirty = base !== saved.base || rows.some(row => row.token) ||
    JSON.stringify(agents) !== JSON.stringify(addresses(saved.rows))
  const invalid = ((base || rows.length) && !validOrigin(base)) ||
    rows.some(row => (!row.has_secret && !row.token) ||
      ['agent', 'url'].some(field => issue(rows, row, field)))

  function edit(next, address = base) {
    setRows(next)
    setBase(address)
    setNotice('')
    setError('')
  }

  async function save(event) {
    event.preventDefault()
    if (!dirty || invalid || saving || gatewayActivationEpoch() !== epoch) return
    setSaving(true)
    setError('')
    try {
      const result = await rest('/agents', {
        method: 'PUT', body: {
          revision: saved.revision, callback_base_url: base,
          agents: agents.map((agent, index) => ({ ...agent, token: rows[index].token }))
        }
      })
      if (gatewayActivationEpoch() !== epoch) return
      if (result.callback_base_url !== base || JSON.stringify(addresses(result.agents)) !== JSON.stringify(agents)) {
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

  function input(row, field, title, placeholder) {
    const problem = issue(rows, row, field)
    const show = problem && row[field] !== ''
    const hint = 'a2a-' + row.id + '-' + field
    return h('label', { style: { ...stack, alignContent: 'start', gap: 6 } },
      h('span', { style: { fontSize: 13, fontWeight: 500 } }, title),
      h(Input, {
        value: row[field], placeholder, disabled: saving, autoFocus: row.fresh && field === 'agent',
        autoComplete: 'off', spellCheck: false,
        'aria-invalid': Boolean(show), 'aria-describedby': show ? hint : undefined,
        onChange: event => {
          const value = event.target.value.trim()
          const next = { ...row, [field]: value }
          if (field === 'agent') {
            next.has_secret = saved.rows.some(item => item.id === row.id && item.agent === value && item.has_secret)
          }
          edit(rows.map(item => item === row ? next : item))
        }
      }),
      show && h('span', { id: hint, style: warning }, problem)
    )
  }

  return h('form', { onSubmit: save, style: stack },
    h('section', { style: card },
      h('label', { style: { ...stack, gap: 6 } },
        h('strong', null, 'Callback base URL'),
        h(Input, { value: base, disabled: saving, spellCheck: false, autoComplete: 'off',
          placeholder: 'https://gateway.example.org', onChange: e => edit(rows, e.target.value.trim()) })
      ),
      h('p', { style: base && !validOrigin(base) ? warning : { ...muted, overflowWrap: 'anywhere' } },
        !base ? 'Enter the address remote agents use to reach Hermes.' :
          validOrigin(base) ? 'Agents send replies to ' + base + '/a2a/notifications' :
            'Enter an HTTP or HTTPS callback base URL without a path or trailing slash.')
    ),
    h('div', { style: bar },
      h('h2', { style: { fontSize: 17, fontWeight: 600, marginRight: 'auto' } }, 'Async agents'),
      h(Button, { type: 'button', variant: 'outline', disabled: saving,
        onClick: () => edit([...rows, { id: nextId.current++, agent: '', url: '', token: '', has_secret: false, fresh: true }])
      }, '+ Add agent')
    ),
    !rows.length && h('p', { style: muted }, 'Add an agent that supports A2A task push notifications.'),
    ...rows.map((row, i) => h('section', {
      key: row.id, role: 'group', 'aria-label': 'Agent ' + (i + 1), style: card
    },
      h('div', { style: columns },
        input(row, 'agent', 'Agent name', 'researcher'),
        input(row, 'url', 'A2A agent URL', 'https://agent.example.org')
      ),
      h('label', { style: { ...stack, gap: 6 } },
        h('span', null, 'Shared secret'),
        h(Input, {
          type: 'password', autoComplete: 'new-password', spellCheck: false, autoCapitalize: 'none',
          value: row.token, disabled: saving,
          placeholder: row.has_secret ? 'Leave blank to keep the saved secret' : 'Paste shared secret',
          onChange: event => edit(rows.map(item =>
            item === row ? { ...row, token: event.target.value.trim() } : item))
        })
      ),
      h('div', { style: bar },
        h(ConnectionTest, {
          row, original: saved.rows.find(item => item.id === row.id), rest, saving,
          valid: !issue(rows, row, 'agent') && !issue(rows, row, 'url')
        }),
        h(Button, { type: 'button', variant: 'ghost', disabled: saving,
          'aria-label': 'Remove ' + (row.agent || 'agent ' + (i + 1)),
          onClick: () => edit(rows.filter(item => item !== row))
        }, 'Remove')
      )
    )),
    h('p', { style: muted }, 'Default profile · Saving enables A2A Async for local chats. Address changes apply to new tasks.'),
    error && h('div', { style: bar }, h('p', { role: 'alert', style: warning }, error), retry),
    h('div', { style: { ...bar, justifyContent: 'flex-end' } },
      h('span', { role: 'status', style: { ...muted, marginRight: 'auto' } },
        notice || (invalid ? 'Complete the callback and agent settings.' : dirty ? 'Unsaved changes' : '')),
      dirty && h(Button, { type: 'button', variant: 'ghost', disabled: saving, onClick: () => edit(saved.rows, saved.base) }, 'Discard changes'),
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
