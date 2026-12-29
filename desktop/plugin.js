import { createElement as h, useEffect, useRef, useState } from 'react'
import { Button, Input, gatewayActivationEpoch, host, useGatewayActivationEpoch, useValue } from '@hermes/plugin-sdk'

const pluginId = 'hermes-a2a-async'
const namePattern = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$/
const muted = { color: 'var(--ui-text-secondary)', fontSize: 13, lineHeight: 1.5 }
const bar = { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 10 }
const stack = { display: 'grid', gap: 14, minWidth: 0 }

// Only the default profile runs the async callback hook. The app-level page
// must never follow the profile of a chat that happens to have focus.
function manage(params) {
  return host.request('plugins.manage', { profile: 'default', ...params })
}

function readPeers(plugin) {
  const field = plugin?.settings_schema?.find(item => item.key === 'peers')
  if (!field) throw new Error('Install the A2A Async agent plugin on the default profile first.')
  const peers = field.value
  if (!Array.isArray(peers) || peers.some(peer =>
    !peer || typeof peer.agent !== 'string' || typeof peer.route !== 'string' || Object.keys(peer).length !== 2
  )) {
    throw new Error('The stored peer list is malformed. Review Agent settings before editing.')
  }
  return peers.map(({ agent, route }) => ({ agent, route }))
}

function fieldError(rows, index, field) {
  const value = rows[index][field]
  if (!value) return 'Required'
  if (!namePattern.test(value)) return 'Use 1–64 letters, digits, dots, underscores or hyphens. Start with a letter or digit.'
  if (rows.some((row, i) => i !== index && row[field] === value)) {
    return field === 'agent' ? 'This agent is already listed.' : 'Each agent needs a different route.'
  }
}

function Editor({ epoch }) {
  const nextId = useRef(0)
  const [saved, setSaved] = useState(null)
  const [rows, setRows] = useState([])
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState('')
  const [reload, setReload] = useState(0)

  useEffect(() => {
    let active = true
    setError('')
    manage({ action: 'list' }).then(({ plugins }) => {
      if (!active || epoch !== gatewayActivationEpoch()) return
      const peers = readPeers(plugins.find(item => item.key === pluginId))
      const initial = peers.map(peer => ({ ...peer, id: nextId.current++ }))
      setRows(initial)
      setSaved(initial)
    }).catch(err => {
      if (active) setError(err.message || 'Could not load agents.')
    })
    return () => { active = false }
  }, [epoch, reload])

  if (!saved) {
    return error
      ? h('div', { style: bar }, h('span', { role: 'alert' }, error),
          h(Button, { variant: 'outline', onClick: () => setReload(reload + 1) }, 'Retry'))
      : h('p', { role: 'status' }, 'Loading agents…')
  }

  const peers = rows.map(({ agent, route }) => ({ agent, route }))
  const dirty = rows.length !== saved.length || rows.some((row, i) =>
    row.agent !== saved[i].agent || row.route !== saved[i].route)
  const invalid = rows.some((_, i) => fieldError(rows, i, 'agent') || fieldError(rows, i, 'route'))
  const removing = saved.some(peer => !peers.some(p => p.agent === peer.agent && p.route === peer.route))

  function edit(next) {
    setRows(next)
    setNotice('')
    setError('')
  }

  async function save(event) {
    event.preventDefault()
    if (!dirty || invalid || saving || gatewayActivationEpoch() !== epoch) return
    setSaving(true)
    setError('')
    try {
      const result = await manage({ action: 'settings', key: pluginId, values: { peers } })
      if (gatewayActivationEpoch() !== epoch) return
      if (!result.ok || JSON.stringify(readPeers(result.plugin)) !== JSON.stringify(peers)) {
        throw new Error('Hermes could not confirm the saved list. Reopen this page to check it.')
      }
      const clean = rows.map(({ id, agent, route }) => ({ id, agent, route }))
      setSaved(clean)
      setRows(clean)
      setNotice('Changes saved')
    } catch (err) {
      setError(err.message || 'Could not save agents. Try again.')
    } finally {
      setSaving(false)
    }
  }

  function input(row, i, field, title, placeholder) {
    const problem = fieldError(rows, i, field)
    const show = problem && (!row.fresh || row[field])
    const hint = 'a2a-' + row.id + '-' + field
    return h('label', { style: { ...stack, gap: 6, flex: '1 1 190px' } },
      h('span', { style: { fontSize: 13, fontWeight: 500 } }, title),
      h(Input, {
        value: row[field], placeholder, disabled: saving, autoFocus: row.fresh && field === 'agent',
        'aria-invalid': Boolean(show), 'aria-describedby': show ? hint : undefined,
        onChange: event => {
          const value = event.target.value
          const next = { ...row, [field]: value }
          if (field === 'route') next.suggest = false
          if (field === 'agent' && row.suggest) next.route = value ? value + '-result' : ''
          edit(rows.map(item => item === row ? next : item))
        }
      }),
      show && h('span', { id: hint, style: { color: 'var(--ui-red)', fontSize: 12 } }, problem)
    )
  }

  return h('form', { onSubmit: save, style: stack },
    h('div', { style: bar },
      h('h2', { style: { fontSize: 17, fontWeight: 600, marginRight: 'auto' } }, 'Async agents'),
      h(Button, { type: 'button', variant: 'outline', disabled: saving,
        onClick: () => edit([...rows, { id: nextId.current++, agent: '', route: '', fresh: true, suggest: true }])
      }, '+ Add agent')
    ),
    h('p', { style: muted }, 'Default profile · Match each native A2A agent to its signed webhook route. Enter names only.'),
    !rows.length && h('p', { style: { ...muted, padding: 20, textAlign: 'center', background: 'var(--ui-bg-card)', borderRadius: 10 } },
      'No async agents. Add an agent to receive its results in the original chat.'),
    ...rows.map((row, i) => h('div', {
      key: row.id, role: 'group', 'aria-label': 'Agent ' + (i + 1),
      style: { ...bar, alignItems: 'flex-start', background: 'var(--ui-bg-card)', borderRadius: 10, padding: 16 }
    },
      input(row, i, 'agent', 'Agent name', 'researcher'),
      input(row, i, 'route', 'Webhook route', 'researcher-result'),
      h(Button, { type: 'button', variant: 'ghost', disabled: saving, style: { marginTop: 24 },
        'aria-label': 'Remove ' + (row.agent || 'agent ' + (i + 1)),
        onClick: () => edit(rows.filter(item => item !== row))
      }, 'Remove')
    )),
    removing && h('p', { style: muted }, 'Before changing or removing a saved pair, finish its pending tasks and disable the old webhook.'),
    error && h('p', { role: 'alert', style: { color: 'var(--ui-red)' } }, error),
    h('div', { style: { ...bar, justifyContent: 'flex-end' } },
      h('span', { role: 'status', style: { ...muted, marginRight: 'auto' } },
        notice || (invalid ? 'Complete each agent and route.' : dirty ? 'Unsaved changes' : '')),
      dirty && h(Button, { type: 'button', variant: 'ghost', disabled: saving, onClick: () => edit(saved) }, 'Discard changes'),
      h(Button, { type: 'submit', disabled: !dirty || invalid || saving }, saving ? 'Saving…' : 'Save changes')
    )
  )
}

function Settings() {
  const epoch = useGatewayActivationEpoch()
  const connected = useValue(host.state.gateway) === 'open'
  return connected ? h(Editor, { key: epoch, epoch }) : h('p', { role: 'status' }, 'Connect to the Hermes gateway to edit agents.')
}

export default {
  id: 'hermes-a2a-async',
  name: 'A2A Async',
  register(ctx) {
    ctx.registerSettingsPage({ id: 'agents', title: 'A2A Async', icon: 'organization', render: () => h(Settings) })
  }
}
