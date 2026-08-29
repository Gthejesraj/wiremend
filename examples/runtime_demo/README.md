# WireMend Runtime Demo

This demo keeps `openapi.json` unchanged while server behavior changes.

```bash
python server.py --mode old
python client_app.py --capture
python server.py --mode new
python client_app.py --capture
wiremend runtime inspect --events .wiremend/runtime/events.jsonl
```

The new server mode rejects `temperature` for `next-gen-model`, even though the OpenAPI contract still lists the same request shape.
