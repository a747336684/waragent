# Timeout and Minister Retry Policy — 2026-08-11

## Requested operational change

The default LLM request timeout is now **120 seconds**. The four minister calls no longer have a separate hard-coded retry count of zero: they inherit the active gateway's `transport_retries` value, exactly as the monarch call does.

## Effective behavior

| Setting | Default | Applies to |
| --- | ---: | --- |
| `timeout_seconds` | 120 seconds | Every individual HTTP attempt |
| `transport_retries` | 2 | Four ministers and monarch |

`transport_retries` means retries in addition to the initial request. With the default value `2`, every seat may perform up to **3 HTTP attempts** before being considered a terminal transport failure.

The retry count remains configurable from the LLM settings surface. A live setting overrides the source default for the running process. Existing persisted settings are deliberately not overwritten by a source update; set `timeout_seconds=120` in the settings page after deployment if the process already has a saved runtime configuration.

## Failure behavior after exhaustion

After all configured attempts fail, the minister is still isolated as `SICK` with:

```text
validation_code=MINISTER_TRANSPORT
MINISTER_TRANSPORT: LlmTimeout: ...
```

The system does not parse an empty response as `NO_MEMO_BLOCK`, does not invent a memo, and does not send a semantic-repair request for a transport failure.

## Verification

Regression coverage verifies that a gateway configured with two retries receives exactly three transport attempts for every minister and the monarch. Configuration tests lock the 120-second default.
