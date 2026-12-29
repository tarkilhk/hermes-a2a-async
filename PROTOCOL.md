# Async peer contract v1

The native Hermes A2A client makes the request. The peer returns a working task promptly and later sends a report to a fixed, signed webhook. This profile uses A2A 1.0 JSON-RPC for dispatch and a custom result format. It does not register standard A2A push notifications.

## 1. Accept a request

Serve an Agent Card at `GET /.well-known/agent-card.json` advertising a same-origin JSONRPC interface at version 1.0. Require the configured bearer token for the private peer. Expect an authenticated POST at the advertised RPC path with `A2A-Version: 1.0` and JSON like this.

```json
{
  "jsonrpc": "2.0",
  "id": "task-835ca7c32b354241",
  "method": "SendMessage",
  "params": {
    "message": {
      "role": "ROLE_USER",
      "messageId": "60fc9086cb1b4ce7a23bbcb07956da86",
      "contextId": "1ad57bb8-70d9-422c-bd76-a98c32e92aac",
      "parts": [{"mediaType":"text/plain","text":"{\"task\":\"Why did the nightly backup fail?\"}"}]
    }
  }
}
```

Parse the one text part as JSON. Accept a nonblank `task` of up to 8192 UTF-8 bytes and optionally `follow_up_to` with a previous request UUID. Reject unknown fields. The configured sender and `params.message.contextId` together identify a request. Hermes regenerates the RPC and message IDs on a retry.

Persist before replying. Echo the RPC ID, use a stable peer task ID, and preserve the supplied context ID.

```json
{
  "jsonrpc": "2.0",
  "id": "task-835ca7c32b354241",
  "result": {
    "task": {
      "id": "investigation-42",
      "contextId": "1ad57bb8-70d9-422c-bd76-a98c32e92aac",
      "status": {"state": "TASK_STATE_WORKING"}
    }
  }
}
```

Replay the original acceptance for an identical retry. If already complete, also resend the saved report. Reject conflicting content under a reused key with a JSON-RPC error. Do not start another investigation. A new question uses a fresh context UUID and a text part containing, for example, the following object serialized as a string.

```json
{"task":"Check the previous night too.","follow_up_to":"1ad57bb8-70d9-422c-bd76-a98c32e92aac"}
```

Require the same authenticated sender and an existing finished parent. Continue the same remote investigation with serialized access. Never accept a destination, credentials or a local Hermes session selector from the task.

## 2. Return one report

Persist a compact JSON object of at most 8192 UTF-8 bytes. POST those bytes with `Content-Type: application/json` to the configured webhook. The result uses snake case. Include exactly the fields shown.

```json
{
  "context_id": "1ad57bb8-70d9-422c-bd76-a98c32e92aac",
  "outcome": "completed",
  "summary": "The backup stopped when its destination ran out of space.",
  "evidence": ["The write failed with ENOSPC at 02:11 UTC."]
}
```

Use `completed` or `failed` with a nonempty summary and an array of evidence strings, which can be empty. For `needs_input`, also include a nonempty `question`. That ends the request. The answer arrives as a follow-up. Omit credentials, raw log dumps and action requests.

Sign the exact request body using the separate webhook secret. For example, in Node.js use a Buffer containing the bytes you will actually send.

```js
import { createHmac } from "node:crypto";

function headers(secret, body) {
  const ts = String(Math.floor(Date.now() / 1000));
  const signature = createHmac("sha256", secret)
    .update(ts + ".").update(body).digest("hex");
  return {
    "Content-Type": "application/json",
    "X-Webhook-Timestamp": ts,
    "X-Webhook-Signature-V2": signature
  };
}
```

## 3. Delivery semantics

Keep the same report and sign each attempt with a fresh timestamp. Retry connection failures, timeouts, HTTP 429 and 5xx with bounded exponential backoff across restarts. Treat HTTP 202 with `status=accepted` or HTTP 200 with `status=duplicate` as transport acceptance. Keep the result available for explicit redelivery. Surface other responses for operator inspection. Do not follow redirects.

There is no separate A2A receipt message. The plugin saves a matching report before returning from the dispatch hook. Hermes can also acknowledge an ignored event or accept an ordinary webhook when the plugin is disabled. A 202 alone cannot prove plugin storage or a model reply. The plugin suppresses duplicate results and retries local gateway submission using the same submission ID. Only the original session is eligible.
