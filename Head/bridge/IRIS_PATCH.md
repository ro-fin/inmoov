# IRIS patch — optional, NOT applied

**`/api/head/speak` does not need a patch.** `Head/voice/server.py` already accepts
`{"type":"say","text":...}` (the voice-tab "test voice" message, `handle()` ~line 996): it runs
`tts()` (the voice is chosen by the text's script, so Tamil text gets the Tamil voice), calls
`notify_head_speech()` (so every `head_client`, including this agent, gets the emotion), then sends
`{"type":"audio"}`, the WAV as one binary frame, and `{"type":"speech_done"}` **to the requesting
socket only**. It does not answer the text, add it to the history or run skills. So the agent opens a
separate, ordinary client connection for each speak request, sends `say`, takes the WAV, plays it on
this laptop (`winsound`) and drives CH11 from the WAV envelope.

## Optional: forward conversation events to head clients

A `head_client` socket only receives `head_ready`, `head_speech`, `head_jaw`, `head_action`, plus
what `handle()` sends to every socket (the first `status`/`memory`/`skills`/`voices`/`jarvis` and `sys`
every 3 s). Every other message goes only to the socket that started the turn, so the agent **cannot
see** `user` (what was heard), `reply`, `listening` or `speech_done` from the jarvis page or the tray
assistant. Today `/api/head/events` therefore has:

| event | source today |
|---|---|
| `emotion` | `head_speech` |
| `speaking` | first `head_speech` / non-zero `head_jaw`, or the agent's own `/speak` |
| `speech_done` | 1.2 s without jaw activity after speaking, or the end of the agent's own `/speak` |
| `state` | agent, serial and IRIS connection changes |
| `user_said`, `reply`, `listening` | **only with the patch below** |

If you want those, this small change to `Head/voice/server.py` is enough (the agent already unwraps
`head_event`; Face Control and jarvis ignore unknown message types):

```diff
@@ async def notify_head_level(level):
     for client in stale:
         HEAD_CLIENTS.discard(client)
 
+async def notify_head_event(obj):
+    """Copy conversation events (status/user/reply/speech_done) to head clients."""
+    if not HEAD_CLIENTS:
+        return
+    message = json.dumps({"type": "head_event", "event": obj})
+    for client in list(HEAD_CLIENTS):
+        try:
+            await client.send(message)
+        except Exception:
+            HEAD_CLIENTS.discard(client)
+
 async def handle(ws):
@@ async def handle(ws):
     async def send(obj):
         await ws.send(json.dumps(obj))
+        if ws not in HEAD_CLIENTS and obj.get("type") in ("status", "user", "reply", "speech_done"):
+            await notify_head_event(obj)
```

Not applied: the rules for this step say nothing under `Head/` outside `Head/bridge/` changes.
