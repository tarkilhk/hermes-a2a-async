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

Open **Settings → Plugins → A2A Async** on the connection that runs your default profile.

1. Click **+ Add agent** and enter the name of a native A2A agent.
2. Check the suggested webhook route. For example, `researcher` suggests `researcher-result`. Edit the route to match your webhook.
3. Add any other agents, then click **Save changes**. You can edit or remove rows and discard unsaved changes.

The form uses the existing `peers` list. Version 0.2.0 entries appear automatically. Hermes also exposes the raw list on the **Agent settings** subpage.

The editor ships with the plugin as its **Desktop UI** component. If you only see the raw field after updating a remote agent, use **Install from Git** with `https://github.com/tarkilhk/hermes-a2a-async` and select **Desktop UI**. Enable it and open the main **A2A Async** page.

Each `agent` must match a native `a2a_agents` name and each `route` must match a dedicated signed webhook. Names are case-sensitive, start with a letter or digit and allow up to 64 ASCII letters, digits, dots, underscores and hyphens. Duplicate agents or routes invalidate the list. An empty list disables new delegations.

**Upgrading from 0.1.0** — The `peers` list replaces the individual `agent` and `route` settings. Drain pending work and disable incoming routes before updating. Add your existing pair in the form before re-enabling the route. The peer protocol is unchanged.

The plugin settings only link names. Configure the native peers and webhooks separately. The example below shows two agents and their corresponding settings in YAML. Merge it into your profile, replace the sample URLs and supply a different bearer token and signing secret for each peer through the gateway environment. Set each peer's fixed result destination to its own `/webhooks/<route>` URL behind a private proxy or tunnel.

```yaml
plugins:
  enabled: [a2a-platform, hermes-a2a-async]
  entries:
    hermes-a2a-async:
      settings:
        peers:
          - agent: researcher
            route: research-result
          - agent: reviewer
            route: review-result

a2a_agents:
  researcher:
    url: https://researcher.example.org
    auth:
      type: bearer
      token: "${RESEARCHER_A2A_TOKEN}"
    timeout: 10
  reviewer:
    url: https://reviewer.example.org
    auth:
      type: bearer
      token: "${REVIEWER_A2A_TOKEN}"
    timeout: 10

platforms:
  webhook:
    enabled: true
    extra:
      host: 127.0.0.1
      port: 8644
      routes:
        research-result:
          signature: generic
          secret: "${RESEARCHER_RESULT_SECRET}"
          prompt: "{__raw__}"
          toolsets: []
          deliver: log
        review-result:
          signature: generic
          secret: "${REVIEWER_RESULT_SECRET}"
          prompt: "{__raw__}"
          toolsets: []
          deliver: log
```

Enable both `a2a` and `hermes-a2a-async` in the toolsets available to your local chat. Preserve the rest of your tool selection. Restart the gateway after setup. Confirm the webhook listener is enabled, the secrets resolve, and each dedicated route is consumed by the plugin before sending sensitive work. Keep the payload template exactly as shown. Drain outstanding work and disable the corresponding webhook before removing a peer, changing its route or unloading the plugin. Without the hook, Hermes can treat a webhook as an ordinary new conversation.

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
