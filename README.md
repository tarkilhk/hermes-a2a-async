# Hermes A2A Async

Send a task to another agent, keep chatting and receive the reply in the same Hermes conversation. The remote agent uses its normal tools, permissions and approval rules.

## Set up

Use Hermes 1.1.2 or later with a file-backed default profile, a local session gateway and `hermes` on its PATH. Install both **Agent** and **Desktop UI** from `https://github.com/tarkilhk/hermes-a2a-async` and enable the plugin on the default profile.

**Version 0.7.0 requires [contract v3](PROTOCOL.md) on both ends.** Finish any outstanding work and remove previously configured agents before upgrading. Add the agents again in the new editor. Older requests and follow-ups stay in the old database.

1. Give each remote agent a shared secret. Use HTTPS or a private loopback tunnel.
2. In **Settings → Plugins → A2A Async**, enter the **Callback base URL** once for Hermes. Use the address agents can reach. For example, `https://gateway.example.org` advertises `https://gateway.example.org/a2a/notifications`. Forward that path to the plugin listener at `127.0.0.1:8644`. Keep this port free of other listeners.
3. Click **+ Add agent**. Enter the agent name, its URL and the same **Shared secret**. If the field says **Already configured**, leave it blank.
4. Click **Save changes** and restart the gateway.

Hermes sends its callback URL with every task. The secret authenticates the request and verifies the signed reply. Keep it out of chat. The plugin stores pasted secrets in the default profile’s `.env` and only references them in agent settings. To rotate a saved secret, enter a replacement and save. Removing or renaming an agent leaves its credential in the profile.

The editor automatically detects gateway credentials by agent name. For example, `research-desk` uses `RESEARCH_DESK_A2A_BEARER`. A credential supplied by the gateway is read-only in Desktop.

Use origins without a path or trailing slash. HTTP is restricted to loopback. For a local tunnel, you can enter a short agent name with an explicit port, such as `http://researcher:9000`. At dispatch the gateway requires that name to resolve exclusively to `127.0.0.1`. It uses the numeric origin for discovery and RPC, so the Agent Card must advertise `http://127.0.0.1:9000/a2a` for that example. This applies only to the agent URL.

Send tasks only to trusted agents. A task can cause changes if the receiving agent has permission to make them.

## Use it

Call `delegate_async()` without arguments in a gateway-owned local chat. It lists agents and reports `receiver_ready` without sending a request. Test with a harmless task before delegating sensitive work.

> Use delegate_async with researcher to find out why the nightly backup failed. Just investigate.

An accepted task is still running. If the result is uncertain, retry with the same agent and `retry_id` set to the returned request ID, with no task. After delivery, use the same chat and agent with a new task and `follow_up_to` set to the previous ID.

## Delivery and trust

- Hermes uses A2A 1.0 JSON-RPC and inline push notifications. The local receiver verifies the signature with the selected agent’s shared secret. It records the first valid reply in SQLite and acknowledges identical retries without starting another turn.
- Keep the receiver running and the agent configured until pending tasks finish. Protect the plugin data directory and its backups. It can contain unfinished tasks and undelivered replies.
- Delivery uses `hermes gateway attach --json` for a single-use local operator ticket. The plugin checks the profile and loopback address, resumes only the original session and queues an automatic turn using a stable submission ID. This requires privileged local gateway access. A restart retries pending reports. Missing sessions are marked undeliverable.

## Development

Run in a Hermes Python environment with the SDK, HTTP clients and dashboard dependencies installed.

```sh
python -m unittest discover -s tests
hermes plugins manifest . --check
hermes plugins validate . --require-sdk --install-deps
```

## License

Copyright 2026 tarkilhk. This project is source-available under the Apache License 2.0 **subject to the Commons Clause v1.0**. You can use it internally, modify it, share it and contribute improvements. The combined terms restrict selling the software when its functionality supplies substantially what is sold. See the [full license](LICENSE).
