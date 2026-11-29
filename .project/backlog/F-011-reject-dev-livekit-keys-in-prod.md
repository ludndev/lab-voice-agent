# F-011 Reject the dev LiveKit API key/secret when APP_ENV=prod

- Source: Earlier plan review rounds
- Severity: low
- Status: done

## Description
The dev key/secret are public defaults; running with them in production would be insecure. Related ticket: T-020.

## Suggested fix
Fail settings validation at startup when APP_ENV=prod and the dev LiveKit key or secret is used.
