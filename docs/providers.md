# Provider capabilities

| Provider | Analysis | Editing | Documented evidence |
|---|---|---|---|
| OpenAI | Responses API image input | Images API edit route | [Vision](https://developers.openai.com/api/docs/guides/images-vision.md), [image generation/editing](https://developers.openai.com/api/docs/guides/image-generation.md) |
| Gemini | Interactions API inline image input | Interactions API image input/output | [Image understanding](https://ai.google.dev/gemini-api/docs/image-understanding), [image generation/editing](https://ai.google.dev/gemini-api/docs/image-generation) |

`portraitune providers` prints the capability ledger. Route support is
documented; deterministic request/response fixtures verify the adapter wire
shapes. Live API routes and specific model access remain unverified until an
authorized, bounded live test is run. No model list is probed, no provider is
substituted, and adapters record the returned model identifier only when the
provider supplies it.

TextGenHub `master` provides ChatGPT and Gemini browser UI automation, plus
DeepSeek API support. Its documented ChatGPT/Gemini calls are text prompts and
do not expose the photo-byte multimodal analysis/editing capabilities needed
here. Its browser routes are therefore not duplicated or modified; direct
OpenAI and Gemini API adapters cover the missing integration boundary.

Batch requests and seed control are explicitly unsupported in this milestone.
Remote image file upload/retrieval is not used; image bytes are sent inline.
Retries are limited to explicit, short `429 Retry-After` responses (at most
two retries). Timeouts and ambiguous transport/server failures are not replayed
automatically because the provider may already have processed and billed them.

Provider usage fields are recorded when returned. Token counts are otherwise
unavailable. Monetary cost is measured only if the response exposes a numeric
cost; analysis cost may be estimated with configured token rates. Image-edit
cost is otherwise unavailable. A configured per-request reservation gates
calls against the per-run cap; it is a local reservation, not a provider-side
hard spending cap.
