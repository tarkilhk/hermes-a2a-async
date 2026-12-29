# Async investigation contract v2

This is a narrow profile of [A2A 1.0](https://a2a-protocol.org/latest/specification/). Hermes sends a task with an inline push configuration. The peer accepts durably, then posts one final Task or input request. No model handles callback credentials. All values in these examples are fictitious.

## Discovery

Authenticate both requests with the operator-provisioned `Authorization: Bearer <agent-token>`. Use TLS or a private loopback tunnel. Hermes requests `GET /.well-known/agent-card.json` on the configured origin. Advertise `capabilities.pushNotifications: true` and an entry in `supportedInterfaces` with `protocolBinding: "JSONRPC"`, `protocolVersion: "1.0"` and an absolute same-origin URL. The client never follows redirects. An interface tenant, if present, is copied to both params and the push configuration.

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
        "url": "https://gateway.example.org/a2a/notifications",
        "authentication": {
          "scheme": "Bearer",
          "credentials": "EXAMPLE_0000000000000000000000000000000000A"
        }
      }
    }
  }
}
```

The single text part is serialized JSON with a nonblank `task` (up to 8192 UTF-8 bytes) and optionally `follow_up_to` (the earlier request UUID). A follow-up gets a new request UUID and callback grant. Continue only a finished parent from the same authenticated sender. Reject unknown task fields, including any callback or chat selectors in the text.

The push URL must match an exact allowlist entry for this authenticated sender. Reject credentials in URLs, redirects, unexpected schemes, query strings, fragments, alternate paths and unapproved destinations. Do not derive destinations from task text. The callback credential is 32 random bytes encoded as 43 unpadded base64url characters. Keep it in private service state only. Never log request bodies or authorization headers or pass transport configuration to a worker.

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

Deduplicate by authenticated sender and context UUID. Retries change the RPC ID only. Never let a retry replace the task, parent, notification URL or credential. Return the existing acceptance for an identical retry and requeue the saved notification if finished. Reject conflicting submissions. A peer using a different Task ID must wait for acknowledgement before delivery. Without an acknowledgement Hermes cannot authenticate that ID and responds with 503 until a retry confirms it.

## Push

POST to the registered URL with `Content-Type: application/a2a+json` and `Authorization: Bearer <credentials from this task's push configuration>`. Use a StreamResponse containing a single Task. The result is a structured data part in the status message.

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

Use `TASK_STATE_COMPLETED` or `TASK_STATE_FAILED` with exactly a nonempty `summary` string and an `evidence` array of strings. For `TASK_STATE_INPUT_REQUIRED`, also include a nonempty `question`. This ends the current request. Hermes maps those states to `completed`, `failed` and `needs_input`. Keep the compact UTF-8 report including `context_id` and `outcome` within 8192 bytes, and the uncompressed notification within 16384 bytes. Exclude raw logs, credentials and action requests.

## Receipt and recovery

HTTP 202 with `{"status":"accepted"}` confirms durable receipt. HTTP 200 with `{"status":"duplicate"}` confirms the same report was already received. Neither confirms a model response. Keep the notification stable across retries. Retry transport failures, 408, 429 and 5xx with bounded backoff. Stop on other errors and surface a sanitized diagnostic. Invalid or expired credentials get 401, a wrong context gets 403 and conflicting results or known Task IDs get 409.

The grant expires 24 hours after Hermes creates the request. It can commit only one result. The receiver keeps a digest to acknowledge repeats. Hermes keeps the raw callback token only while dispatch is uncertain, then discards it. The peer must protect its retry copy and expire it. The original local session is selected solely from Hermes's ledger.
