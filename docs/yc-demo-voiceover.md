# WireMend YC Demo Voiceover

This is WireMend. It detects and repairs broken third-party API integrations.

In this example, the API provider changes its behavior, but the published
OpenAPI contract does not change.

Before the provider change, this application call works normally and returns
HTTP 200.

Now the provider stops accepting the `temperature` parameter. The same
application code starts failing with HTTP 400.

WireMend uses the runtime failure itself as evidence. It classifies the failure
as a contract mismatch and traces it back to the exact source location.

Because the error explicitly identifies the unsupported parameter, WireMend can
make a deterministic repair instead of asking an AI model to guess.

The change is validated in an isolated workspace.

Finally, WireMend replays the failure. Before the repair it returns 400. After
the repair it returns 200.

So even though the API specification never changed, WireMend detected the
runtime break, found the affected code, repaired it, and validated the fix.
