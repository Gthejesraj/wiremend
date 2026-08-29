---
name: Runtime compatibility report
about: Share a runtime API failure pattern WireMend should understand
title: ""
labels: runtime
assignees: ""
---

## Provider or API

Name the API provider or endpoint family if it is safe to share.

## Failure Shape

Describe the sanitized error shape, status code, and high-level request shape.
Do not paste credentials, tokens, raw payloads, or private customer data.

## Expected Repair

What conservative migration would remove the observed failure?

## Reproduction

If possible, provide a minimal local reproduction or sanitized test fixture.

## Notes

WireMend runtime replay proves removal of an observed failure, not full semantic
correctness.
