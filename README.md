# Hermes A2A Async

Ask a remote agent to investigate something, keep chatting, and get the findings back in the conversation where you asked. You can close the client while the investigation runs.

The plugin adds one tool, `delegate_async`. It uses the built-in Hermes A2A client to hand off work. A compatible peer pushes a signed result to a Hermes webhook. The plugin queues an automatic turn in the saved chat so Hermes can interpret the findings or ask a follow-up question.

**Peer requirement** — The remote agent must implement the [callback contract](PROTOCOL.md). An ordinary A2A agent that only returns a synchronous answer will not work. The callback is an application convention over Hermes webhooks.

## Install

Use a Hermes build with the Python SDK, native A2A tools and a local session gateway. The default profile can delegate to multiple peers. Each request targets one peer. The gateway must be running with `hermes` on its PATH. The plugin uses the WebSocket client shipped with Hermes.

```sh
hermes plugins install tarkilhk/hermes-a2a-async --enable
```

## Configure peers

In Hermes Desktop, use **Install from Git** with `https://github.com/tarkilhk/hermes-a2a-async`. Install or update both the **Agent** and **Desktop UI** components. Enable the plugin and the built-in A2A plugin on the default profile.

Each peer needs its own bearer token and a different webhook signing secret. Provision them on the peer and in the Hermes gateway environment. For an agent named `researcher`, the suggested variable names are `RESEARCHER_A2A_BEARER` and `RESEARCHER_A2A_SIGNING_SECRET`. Restart the gateway if needed to load new environment variables.

Open **Settings → Plugins → A2A Async** on the default profile.

1. Choose **+ Add agent** or complete an existing name and route.
2. Enter the **Agent name** and **A2A agent URL**. Use the origin Hermes can reach, such as `https://agent.example.org`, without a path or trailing slash.
3. Check the **Webhook callback URL**. Keep the suggested path (for example, `/webhooks/researcher-result`) when the remote agent already has its destination. You can also enter the full address that agent calls, such as `https://gateway.example.org/webhooks/researcher-result`. Only the path determines the Hermes route. The full URL is recorded with the peer for reference. Configure the matching destination on the remote agent separately. A task never supplies a callback destination or signing key.
4. Expand **Credential variables** to change the suggested names. Enter environment variable names only. The editor checks that the references resolve and keeps secret values out of Desktop and the saved settings.
5. Click **Save changes**. Restart the gateway to apply changes. Verify a signed test report reaches the initiating chat before sending sensitive work.

The editor accepts HTTPS and loopback HTTP. Each agent needs a unique name and route. Names are case-sensitive and allow 1–64 ASCII letters, digits, dots, underscores and hyphens, starting with a letter or digit.

### What changes on save

The plugin uses the authenticated Hermes dashboard API and the file-backed default profile. One locked update writes the native A2A peers, dedicated signed webhook routes and plugin mappings. It adds `a2a` and `hermes-a2a-async` to the local chat toolsets and enables the webhook listener. A new listener binds to `127.0.0.1:8644`. Keep it private and configure any required tunnel separately. If a tunnel changes the port, use the address reachable from the peer in the callback field.

The editor refuses collisions with independently configured peers or routes. Manually managed native entries linked through **Agent settings** remain outside the editor. Finish pending work before changing or removing an agent. Removal deletes the editor's peer and route while leaving the shared listener and toolsets enabled. Disable incoming routes before unloading the plugin. Without the hook, Hermes can treat a webhook as an ordinary new conversation.

## Try it

Call `delegate_async()` without arguments in a gateway-owned local chat to list configured async agents. This reads settings and sends no requests. Choose one agent per task.

> Use delegate_async with researcher to find out why the nightly backup failed. Just investigate.

A delegation returns a `request_id` and a status. An accepted task is still running. For an uncertain send, pass only the same `agent` and `retry_id` set to that request ID. The plugin resends the original request under the same ID. If the peer rejected the request, fix the cause first. After delivery, use the same agent in the same chat and pass the previous ID as `follow_up_to` with a new task to continue the investigation.

## Trust and recovery

- Use trusted, read-only peers. Each peer enforces its own permissions. The plugin restricts its tool to the configured names. Enabling the native A2A toolset also exposes Hermes's own tools separately.
- The native A2A client sends the task and handles peer authentication, redaction and history. Hermes authenticates callbacks. Never configure an unsigned route. The plugin checks the webhook source, route, report schema and saved request. A result must match both the saved agent and its original route. The first valid result is final.
- The plugin stores routing records in its profile data directory in SQLite. Uncertain requests retain their body for retries. Pending and undeliverable reports retain their contents. Delivered reports keep identifying metadata for follow-ups and duplicate suppression. Hermes also keeps the chat transcript.
- Delivery runs in an SDK background task. It invokes `hermes gateway attach --json` as the gateway user for a single-use local operator ticket. This is privileged access. The plugin checks the profile and loopback address, resumes only the saved session and submits a queued automatic turn with a stable ID. It never sends the ticket or session ID to the peer.
- A restart retries saved reports. A missing session leaves the result undeliverable. There is no automatic resend of outbound tasks on startup. Hermes only permits nested A2A calls during an authorized tool invocation. Keep a copy of the result at the peer for redelivery if its webhook was misconfigured or the plugin was unavailable.

## Development

Run in a Hermes Python environment with the SDK installed.

```sh
python -m unittest discover -s tests
hermes plugins manifest . --check
hermes plugins validate . --require-sdk --install-deps
```

The integration was exercised with [this Hermes revision](https://github.com/NousResearch/hermes-agent/tree/d03da8d8fa33f8c6f1594da7f1fa7c443da6a9a2) and simulated model and peer endpoints. See the [Hermes A2A](https://hermesagent.com/docs/user-guide/messaging/a2a), [webhook](https://hermesagent.com/docs/user-guide/messaging/webhooks) and [local gateway](https://hermesagent.com/docs/developer-guide/gateway-local-sessions) documentation.

## License

Copyright 2026 tarkilhk. This project is source-available under the Apache License 2.0 **subject to the Commons Clause v1.0**. You can use it internally, modify it, share it and contribute improvements. The combined terms restrict selling the software, including paid products or services that derive their value entirely or substantially from its functionality. See the [full license](LICENSE). Contributions are welcome under these same terms.
