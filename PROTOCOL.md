# Async task contract v3

This is a narrow profile of [A2A 1.0](https://a2a-protocol.org/latest/specification/). Hermes sends a task with an inline push configuration. The peer accepts durably, then posts one final Task or input request. Each pair shares one secret of 16–512 bearer token characters (letters, digits, `.`, `_`, `~`, `+`, `/`, `-` and optional trailing `=` padding). The agent runs tasks with its normal permissions and approval rules. All values in these examples are fictitious.

## Discovery

Authenticate both requests with the shared secret in `Authorization: Bearer <secret>`. Use TLS or a private loopback tunnel. Hermes requests `GET /.well-known/agent-card.json` on the configured origin. Advertise `capabilities.pushNotifications: true` and an entry in `supportedInterfaces` with `protocolBinding: "JSONRPC"`, `protocolVersion: "1.0"` and an absolute same-origin URL. The client never follows redirects. An interface tenant, if present, is copied to both params and the push configuration.

## SendMessage

POST to the advertised RPC URL with `Content-Type: application/json` and `A2A-Version: 1.0`.

```json
{
  "jsonrpc": "2.0",
  "id": "2501da9c01424d4f8bc7c9f7ccdcbead",
  "method": "SendMessage",
  "params": {
    "message": {
      "messageId": "1ad57bb8-70d9-422c-bd76-a98c32e92aac",
      "contextId": "1ad57bb8-70d9-422c-bd76-a98c32e92aac",
      "role": "ROLE_USER",
      "parts": [{"mediaType":"text/plain","text":"{\"task\":\"Why did the nightly backup fail?\"}"}]
    },
    "configuration": {
      "returnImmediately": true,
      "taskPushNotificationConfig": {
        "url": "https://gateway.example.org/a2a/notifications"
      }
    }
  }
}
```

The single text part is serialized JSON with a nonblank `task` (up to 8192 UTF-8 bytes) and optionally `follow_up_to` (the earlier request UUID). A follow-up gets a new request UUID and continues the finished parent session. Reject unknown task fields, including any callback or chat selectors in the text.

The authenticated caller supplies the complete callback URL in `params.configuration.taskPushNotificationConfig.url`. POST to that URL as supplied. The caller chooses the path. Hermes uses `/a2a/notifications` in this example. Peers must neither require that path nor append it. Accept both HTTP and HTTPS callback URLs, including LAN hostnames and addresses. Reject user information, query strings, fragments and redirects. Never take a destination from the task text. Keep transport credentials and callback metadata out of agent prompts and logs.

## Acknowledgement

Persist before responding. Echo the JSON-RPC ID and the original context. Use the request UUID as the Task ID so a callback can arrive before, or instead of, a successful acknowledgement.

```json
{
  "jsonrpc": "2.0",
  "id": "2501da9c01424d4f8bc7c9f7ccdcbead",
  "result": {
    "task": {
      "id": "1ad57bb8-70d9-422c-bd76-a98c32e92aac",
      "contextId": "1ad57bb8-70d9-422c-bd76-a98c32e92aac",
      "status": {"state": "TASK_STATE_WORKING"}
    }
  }
}
```

Deduplicate by context UUID. Retries change the RPC ID only. Never let a retry replace the task, parent or notification URL. Return the existing acceptance for an identical retry and requeue the saved notification if finished. Reject conflicting submissions. A peer using a different Task ID must wait for acknowledgement before delivery. Without an acknowledgement Hermes cannot authenticate that ID and responds with 503 until a retry confirms it.

## Push

POST to the registered URL with `Content-Type: application/a2a+json` and one `X-A2A-Signature: sha256=<lowercase hex>` header. Compute HMAC-SHA256 over the exact bytes you send using the same shared secret as UTF-8 text. Do not base64-decode the secret. Keep the secret out of the callback. In Node.js:

```js
import { createHmac } from 'node:crypto'
const body = Buffer.from(JSON.stringify(notification), 'utf8')
const signature = 'sha256=' + createHmac('sha256', secret).update(body).digest('hex')
```

Use a StreamResponse containing a single Task. The result is a structured data part in the status message.

```json
{
  "task": {
    "id": "1ad57bb8-70d9-422c-bd76-a98c32e92aac",
    "contextId": "1ad57bb8-70d9-422c-bd76-a98c32e92aac",
    "status": {
      "state": "TASK_STATE_COMPLETED",
      "message": {
        "messageId": "5245755e-9b77-4759-a576-97c24cba44c3",
        "role": "ROLE_AGENT",
        "parts": [{"data": {"summary":"The backup volume is full.","evidence":["The write failed with ENOSPC."]}}]
      }
    }
  }
}
```

For the exact JSON block above (LF line endings, no final newline), the example secret `example-shared-secret` gives `X-A2A-Signature: sha256=7dbb4945af77c0ce1693013eee6de789fe32093b682db54725583128f3da6cd9`.

Use `TASK_STATE_COMPLETED` or `TASK_STATE_FAILED` with exactly a nonempty `summary` string and an `evidence` array of strings. For `TASK_STATE_INPUT_REQUIRED`, also include a nonempty `question`. This ends the current request. Hermes maps those states to `completed`, `failed` and `needs_input`. Keep the compact UTF-8 report including `context_id` and `outcome` within 8192 bytes, and the uncompressed notification within 16384 bytes. The agent’s normal reply goes in `summary`. Use an empty array when there is no evidence. Exclude credentials.

## Receipt and recovery

HTTP 202 with `{"status":"accepted"}` confirms durable receipt. HTTP 200 with `{"status":"duplicate"}` confirms the same report was already received. Neither confirms a model response. Keep the notification stable across retries. Retry transport failures, 408, 429 and 5xx with bounded backoff. Stop on other errors and surface a sanitized diagnostic. A missing or invalid signature, unknown context or expired request gets 401. Conflicting results or known Task IDs get 409.

Hermes selects the agent and the original chat from its local request record using the context UUID. It verifies the signature with that agent’s configured secret before accepting a result. Replies are accepted for up to 24 hours. Identical retries cannot start another chat turn.
