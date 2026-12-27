# NDR Rescue Evaluation

Evaluation with Groq LLM fallback enabled (`LLMAdapter`) and `MockTMS` write-back verification.

## Outcome accuracy

| Language | Correct | Total | Accuracy |
|---|---:|---:|---:|
| en | 72 | 73 | 98.6% |
| hi | 54 | 58 | 93.1% |
| hinglish | 71 | 71 | 100.0% |
| ta | 36 | 38 | 94.7% |

| Outcome | Correct | Total | Accuracy |
|---|---:|---:|---:|
| address_update | 42 | 42 | 100.0% |
| close_politely | 12 | 19 | 63.2% |
| no_promise | 11 | 11 | 100.0% |
| no_reply | 17 | 17 | 100.0% |
| opt_out | 11 | 11 | 100.0% |
| prepaid | 24 | 24 | 100.0% |
| reattempt | 79 | 79 | 100.0% |
| redirect | 14 | 14 | 100.0% |
| rto | 23 | 23 | 100.0% |

**Overall:** 233/240 (97.1%)

## Confusion matrix

| gold \\ predicted | address_update | close_politely | no_promise | no_reply | opt_out | prepaid | reattempt | redirect | rto |
|---|---|---|---|---|---|---|---|---|---|
| address_update | 42 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| close_politely | 0 | 12 | 0 | 0 | 0 | 0 | 0 | 7 | 0 |
| no_promise | 0 | 0 | 11 | 0 | 0 | 0 | 0 | 0 | 0 |
| no_reply | 0 | 0 | 0 | 17 | 0 | 0 | 0 | 0 | 0 |
| opt_out | 0 | 0 | 0 | 0 | 11 | 0 | 0 | 0 | 0 |
| prepaid | 0 | 0 | 0 | 0 | 0 | 24 | 0 | 0 | 0 |
| reattempt | 0 | 0 | 0 | 0 | 0 | 0 | 79 | 0 | 0 |
| redirect | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 14 | 0 |
| rto | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 23 |

## Failure list

- `CONV030`: expected `close_politely`, got `redirect`
- `CONV075`: expected `close_politely`, got `redirect`
- `CONV091`: expected `close_politely`, got `redirect`
- `CONV093`: expected `close_politely`, got `redirect`
- `CONV113`: expected `close_politely`, got `redirect`
- `CONV147`: expected `close_politely`, got `redirect`
- `CONV192`: expected `close_politely`, got `redirect`

## Estimated cost

- Estimated tokens: `13565`
- Projected Groq paid-tier cost (`openai/gpt-oss-20b`): `₹0.015/call` × `2.5` avg calls/rescue
- Configured rate: `₹26.18 per 1M tokens`
- ₹ cost per rescued shipment: `₹0.04`
