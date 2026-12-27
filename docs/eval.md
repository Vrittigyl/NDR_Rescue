# NDR Rescue Evaluation

Evaluation with Groq LLM fallback enabled (`LLMAdapter`) and `MockTMS` write-back verification.

## Outcome accuracy

| Language | Correct | Total | Accuracy |
|---|---:|---:|---:|
| en | 93 | 94 | 98.9% |
| hi | 64 | 69 | 92.8% |
| hinglish | 88 | 88 | 100.0% |
| ta | 47 | 49 | 95.9% |

| Outcome | Correct | Total | Accuracy |
|---|---:|---:|---:|
| address_update | 55 | 55 | 100.0% |
| close_politely | 12 | 20 | 60.0% |
| no_promise | 17 | 17 | 100.0% |
| no_reply | 21 | 21 | 100.0% |
| opt_out | 15 | 15 | 100.0% |
| prepaid | 31 | 31 | 100.0% |
| reattempt | 97 | 97 | 100.0% |
| redirect | 18 | 18 | 100.0% |
| rto | 26 | 26 | 100.0% |

**Overall:** 292/300 (97.3%)

## Confusion matrix

| gold \\ predicted | address_update | close_politely | no_promise | no_reply | opt_out | prepaid | reattempt | redirect | rto |
|---|---|---|---|---|---|---|---|---|---|
| address_update | 55 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| close_politely | 0 | 12 | 0 | 0 | 0 | 0 | 0 | 8 | 0 |
| no_promise | 0 | 0 | 17 | 0 | 0 | 0 | 0 | 0 | 0 |
| no_reply | 0 | 0 | 0 | 21 | 0 | 0 | 0 | 0 | 0 |
| opt_out | 0 | 0 | 0 | 0 | 15 | 0 | 0 | 0 | 0 |
| prepaid | 0 | 0 | 0 | 0 | 0 | 31 | 0 | 0 | 0 |
| reattempt | 0 | 0 | 0 | 0 | 0 | 0 | 97 | 0 | 0 |
| redirect | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 18 | 0 |
| rto | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 26 |

## Failure list

- `CONV030`: expected `close_politely`, got `redirect`
- `CONV075`: expected `close_politely`, got `redirect`
- `CONV091`: expected `close_politely`, got `redirect`
- `CONV093`: expected `close_politely`, got `redirect`
- `CONV113`: expected `close_politely`, got `redirect`
- `CONV147`: expected `close_politely`, got `redirect`
- `CONV192`: expected `close_politely`, got `redirect`
- `CONV264`: expected `close_politely`, got `redirect`

## Estimated cost

- Estimated tokens: `17098`
- Projected Groq paid-tier cost (`openai/gpt-oss-20b`): `₹0.015/call` × `2.5` avg calls/rescue
- Configured rate: `₹26.18 per 1M tokens`
- ₹ cost per rescued shipment: `₹0.04`
