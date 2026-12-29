# Hermes A2A Async

Delegate a read-only investigation, keep chatting and receive the findings in the original Hermes conversation. The remote agent can also ask a question that you answer with a follow-up.

The plugin implements the [async investigation contract](PROTOCOL.md) using A2A 1.0 JSON-RPC and per-task push notifications. The built-in Hermes client does not expose inline push registration. This plugin dispatches directly and owns a private receiver. It does not need native A2A peer entries, a Hermes webhook or a shared callback signing secret. A generic A2A peer must support the specific request and result profile documented here.

## Set up

Use Hermes 1.1.2 or later with a file-backed default profile, a local session gateway and `hermes` on the gateway's PATH. In Hermes Desktop, use **Install from Git** with `https://github.com/tarkilhk/hermes-a2a-async`. Install or update both the **Agent** and **Desktop UI** components. Enable the plugin on the default profile.

**0.5.0 is a breaking change.** Drain old investigations before upgrading. Remove any obsolete fixed callbacks and free loopback port 8644 before using this receiver. Configure the new agents from scratch. There is no automatic conversion of the old webhook settings or request database. This editor leaves native Hermes peers, webhook settings and unrelated tools alone.

1. Provision a separate bearer token on each remote agent. Protect the network with HTTPS or a private loopback tunnel.
2. Open **Settings → Plugins → A2A Async**. Set **Callback base URL** to the origin the remote agents can reach. For example, `https://gateway.example.org` advertises `https://gateway.example.org/a2a/notifications`. Forward that exact path to the plugin's listener on `127.0.0.1:8644`. Configure the **full URL** on the remote agent's allowlist for this sender.
3. Click **+ Add agent**. Enter the name and the agent origin as seen from Hermes, such as `https://agent.example.org`. Paste the agent’s token in **Bearer token**. If the field says **Already configured**, leave it blank. For a different return network, expand **Override callback address** and enter that agent's callback base URL.
4. Click **Save changes**. This also enables the plugin toolset for local chats. Restart the gateway to load the settings and environment. The listener needs exclusive use of its port.

Hermes saves a pasted token in the default profile’s `.env` and writes only a reference to the agent settings. The editor never returns a stored token. To rotate a saved token, enter the replacement and save. Removing or renaming an agent leaves its credential in the profile.

The name determines the credential. For example, `research-desk` uses `RESEARCH_DESK_A2A_BEARER`. If the gateway supplies that credential, the editor detects it automatically and leaves it read-only. Restart the gateway after provisioning an external credential. Version 0.6.0 requires the generated name. Before upgrading, remove any entries with custom variable names and add them again after updating both components.

Use origins without a path or trailing slash. HTTP is restricted to loopback. For a local tunnel, you can enter a short agent name with an explicit port, such as `http://researcher:9000`. At dispatch the gateway requires that name to resolve exclusively to `127.0.0.1`. It uses the numeric origin for discovery and RPC, so the Agent Card must advertise `http://127.0.0.1:9000/a2a` for that example. This applies only to the agent URL.

Only send nonsecret investigation text to trusted peers. A remote agent must enforce its own read-only permissions.

## Use it

Call `delegate_async()` without arguments in a gateway-owned local chat. It lists agents and reports `receiver_ready` without sending a request. Test with a harmless task before delegating sensitive work.

> Use delegate_async with researcher to find out why the nightly backup failed. Just investigate.

An accepted task is still running. If the result is uncertain, retry with the same agent and `retry_id` set to the returned request ID, with no task. The credential and destination stay fixed. After delivery, use the same chat and agent with a new task and `follow_up_to` set to the previous ID.

## Delivery and trust

- The agent bearer authenticates discovery and dispatch. Hermes requires an advertised same-origin JSON-RPC interface with push support. Each request also gets a fresh, 24-hour bearer credential scoped to its result. It travels in A2A configuration and never in the task text.
- The loopback listener authenticates the callback, checks task identity and saves the first valid report to private SQLite storage before acknowledging it. It accepts identical retries without starting a second turn. Issued grants remain valid until expiry even if an agent is removed. Keep the receiver running until outstanding work has drained.
- The plugin stores unfinished tasks, uncertain-send credentials and pending or undeliverable reports under the profile's plugin data directory. Protect this directory and its backups. Hermes retains conversation history.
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
