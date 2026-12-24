# Request and server options

The model catalog records each configuration’s display name and full model digest.

[paper_models.json](../configs/paper_models.json) maps configuration IDs to exact Ollama tags and quantizations. [paper_options.json](../configs/paper_options.json) is the full per-configuration catalog. Each entry contains the native `ollama` payload fields, the `openai` projection, paper `server_settings`, and `wall_time_seconds`.

| Configuration | Native `think` | Context | Output cap | Wall seconds | OpenAI-compatible differences from the common projection |
| --- | --- | ---: | ---: | ---: | --- |
| gemma4-12b-n | false | 69,632 | 65,536 | 3,269 | — |
| gemma4-26b-a4b | false | 69,632 | 65,536 | 2,409 | — |
| gemma4-31b | false | 69,632 | 65,536 | 7,924 | — |
| gpt-oss-20b-low | low | 77,824 | 73,728 | 4,213 | `reasoning_effort: "low"`, `max_completion_tokens` |
| llama31-8b-n | null | 69,632 | 65,536 | 4,129 | Three stop strings |
| llama32-3b-n | null | 69,632 | 65,536 | 2,598 | Three stop strings |
| qwen35-2b-n | false | 69,632 | 65,536 | 1,227 | — |
| qwen35-4b-n | false | 69,632 | 65,536 | 1,878 | — |
| qwen35-9b-n | false | 69,632 | 65,536 | 2,356 | — |
| qwen36-35b-a3b | false | 69,632 | 65,536 | 2,009 | — |
| qwen38-27b | false | 69,632 | 65,536 | 5,797 | — |

Paper profiles use temperature 0, seed 20261022, `top_p=1` and zero frequency and presence penalties. Native profiles stream, request log probabilities with zero alternative top log probabilities, keep the model loaded for 30 minutes, disable context shift and truncation, and use `num_gpu=999`, `top_k=1`, `min_p=0`, `repeat_last_n=64`, `repeat_penalty=1` and `typical_p=1`. The Llama profiles use `<|start_header_id|>`, `<|end_header_id|>` and `<|eot_id|>` as stops in both API modes. The other native profiles use an empty stop list. The 12B Gemma profile sets `draft_num_predict=0` and its server spec type is `none`.

For the paper runtime use Ollama 0.32.15 with Flash Attention, a `q8_0` KV cache, one parallel request and one loaded model. The catalog's `server_settings` document the server environment. `--paper-config` applies only the request options and client wall cap.

The common OpenAI-compatible projection sends `temperature`, `seed`, `top_p`, `frequency_penalty`, `presence_penalty` and the output cap as `max_tokens`. The table lists profile-specific changes. It uses a non-streaming reply by default. A server may support `stream`, `logprobs` and `top_logprobs` as overrides. Check support for seed, stop and reasoning effort on your endpoint. A portable thinking-off flag and a portable chat-template control are unavailable.

Ollama 0.32.15 accepts `{"reasoning_effort": "none"}` for its `/v1/chat/completions` path. Pass it through `--options` to request that runtime's thinking-off behavior for models such as Qwen3.5.

Native generation options including `num_ctx`, `num_gpu`, `top_k`, `min_p`, repeat controls, `typical_p` and draft settings have no portable OpenAI-compatible equivalent. Model retention, shift, truncation, KV cache and speculative decoding settings are runtime-specific. The wall cap is enforced by the client and has no request field.

For custom settings, pass `--options FILE.json` with native sampling controls inside `options` for Ollama or API fields at the top level for OpenAI-compatible servers. Put `wall_time_seconds` at the top level for either API. A custom OpenAI-compatible file could contain `{"max_tokens": 512, "temperature": 0, "wall_time_seconds": 120}`. To use a provider's `max_completion_tokens`, supply that field in place of `max_tokens`.

Without `--paper-config`, the default payload sets temperature 0 and the output cap from the matching model profile or the catalog default. The matching profile also supplies the default wall cap. These defaults permit smoke tests with only an endpoint and a model. Check the endpoint's supported options for longer runs.
