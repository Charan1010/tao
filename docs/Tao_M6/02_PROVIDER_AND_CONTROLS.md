# Downstream capabilities — model and renderer are different knobs
Verified 26 Dec 2026 against Microsoft Learn and provider documentation; actual Azure deployment/quota/rates and response capture remain unverified.

## Initial Azure model: FLUX.2-pro
The existing architecture names FLUX.2 Pro. Use its documented provider endpoint, not the unrelated OpenAI-style image generation endpoint. Azure documents one PNG/JPEG output, up to 4 MP and eight reference images; FLUX.2 Flex allows ten and explicit guidance/steps. Reference-aware generation matters more to this small film than raw throughput. No claim that Pro is more lifelike than every other model. Compare selected pairs after the first working trial; do not churn providers before baseline.

| Knob | What it changes | Tao policy |
|---|---|---|
| prompt | visual subject, action, composition, look, lighting, space, atmosphere, negative constraints expressed as positive descriptions | LLM director compiles one rich specific prompt per asset, not raw narration |
| width, height | native framing, pixel count, billing, crop headroom | start 1152x2048 (9:16, 2.359 MP, both multiples of 64); 768x1344 is approximate ratio lower-cost audition only; exact target 1080x1920 in M7; validate actual dimensions and provider allowed limits |
| seed | reproducibility/alternate candidates | Python assigns stable per-asset seed when supported; explicit variation on repair; no promise of identical pixels or identity |
| input_image, input_image_2... | reference image content, visual continuity, edit conditioning | only accepted generated/reference assets, named roles, correct order; app cap 2 refs by default, max <= provider cap; cost of input pixels and leakage considered |
| output_format | image encoding | PNG for preferred intermediates if accepted; JPEG supported fallback, log exact format |
| num_images | candidate quantity in Azure pro example | 1; generate further only within explicit retry budget |
| prompt up/unsampling | provider-side prompt expansion/translation may change intent | docs use inconsistent naming; omit until actual deployed schema confirms field, default known behavior in provenance |
| safety_tolerance | provider moderation | default/fixed safe, not LLM-controlled; do not loosen to avoid policy blocks; configure content safety as required by Azure |
| guidance | strength of prompt adherence | Flex documented 1.5–10, default 4.5. Pro Azure article broadly claims support but direct BFL model schema can differ; do not send optional numerical args on Pro until confirmed against actual deployment. Higher is not necessarily better. |
| steps | inference passes and compute | Flex documented max/default 50; use tested preset, not arbitrary token LLM parameter. Pro only after capability probe. |
| negative_prompt/CFG/denoise/sampler/LoRA/ControlNet | local-model controls sometimes available | no documented need or guarantee on Azure FLUX.2-pro, do not send invented fields; use positive prompt, references. |
| model/deployment/api-version | actual service and weights | operator-selected; model ID and URL path distinct. Store provider metadata and returned actual version if present. LLM never chooses unauthorized deployment. |

Creative controls belong in structured direction: subject identity/costume/age only as justified, pose and activity, environment, era, scale, foreground–midground–background, composition, camera angle/distance, illustrative medium, palette/colors, lighting direction/time, texture, focus/depth, focal point, crop room, overlay blank space, difference vs neighboring shot, repeated motif. These are **prompt/conditioning controls**, not separate API parameters. A requested slow pan is not a still-generator parameter: prepare room for crop; FFmpeg moves the camera later. Also no unsupported "temperature" on diffusion. For the text LLM retain existing Azure LLM adapter, structured schema, explicit reasoning task and output budget; temperature only if supported in the existing adapter, compare at controlled setting. No free-form provider JSON.

## Alternatives and tradeoffs
- FLUX.2-flex: 10 refs, documented guidance/steps; test if stronger adherence or detail matters. Extra cost/latency and tuning not justified before comparison. 
- GPT Image family: Azure image generation/edit API, model-specific size/quality, format/compression, background, multiple input/reference images and mask on edit where supported. Evaluate selected current deployment in catalogue, actual region and cost. Do not assume arbitrary dimensions or older 1024x1536 options on every modern model. No need to provision now.
- FLUX.1 Kontext pro: single reference and lower resolution; backup for continuity, not initial route.
- Later optional real motion: MiniMax, Kling, LTX via Foundry fal preview; these are video, not still-image options. Check exact provider/model availability/security/cost before enabling. No video model in initial paid scope.

## Operator setup (not execution authorization)
In same Foundry project, open Model catalog, search exact `FLUX.2-pro`, inspect model card/deployment terms/quotas and billing, select appropriate Global Standard deployment if available for the subscription, deploy only after user chooses. Record effective resource URL and model/deployment identifier from its details. No new VM/GPU infrastructure required for managed inference. Use API key from resource key store or Entra token from managed identity later. Never paste key in chat or logs. GitHub repo secret e.g. `AZURE_FLUX_API_KEY`; repository variables `AZURE_FLUX_URL`, `AZURE_FLUX_DEPLOYMENT` and explicit path/version config. Do not reuse Speech region/key; same project can still have separate resources. Confirm provider-specific endpoint against deployed example, not guessed name.

Documented Azure pattern:
```http
POST https://<resource>.api.cognitive.microsoft.com/providers/blackforestlabs/v1/flux-2-pro?api-version=preview
Authorization: Bearer <key-or-Entra-token>
Content-Type: application/json
```
```json
{"model":"FLUX.2-pro","prompt":"Portrait composition of a contemplative person beside a quiet river, soft morning light, restrained natural tones, open crop margins.","width":1152,"height":2048,"output_format":"png","num_images":1}
```
This is a design example, NOT a tested request. First authorized smoke uses exact model deployment example, one image, verifies response. Azure docs describe URL or base64 response; direct BFL docs may have asynchronous job/polling. Do not fabricate exact response members: capture sanitized live shape and support documented variants with fixtures. Persist request ID/status when returned, securely retrieve URL bytes (approved host/signed URL; no arbitrary URL from model), verify image MIME/decode/dimensions. Never print credentials or signed query strings. Review direct BFL schema for input refs but use Azure-specific auth/route, not BFL public account. Reference images are base64 in documented Azure request.

## Cost and limits
Initial current episodes require 13 base unique assets; reserve only a user-configured number of repair images, e.g. <=2 per episode, not automatic infinite generations. 1152×2048 = 2.359 MP output each, 13 = 30.67 MP raw output; billing may round/charge initial and additional MP and reference inputs. Azure pricing page lists tiers but did not expose live numerical rate in retrieved public view. Use Azure calculator/deployment price to compute exact estimate with input MP and repair allowance; don't assume direct BFL prices equal Azure. Set budget before dispatch; log model, input/output dimensions, request IDs, estimated cost, latency and provider billable usage when returned. Rate cap from actual quota, concurrency start 1–2 independent requests; honor documented Retry-After. Never blindly retry uncertain billed submissions. Cache verified outputs by complete request+reference hash.

## Primary references
- Microsoft Azure [FLUX deployment and API](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/how-to/use-foundry-models-flux)
- Microsoft Azure [model-specific capabilities](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure?pivots=azure-direct-others)
- BFL [FLUX.2 family](https://docs.bfl.ai/flux_2/flux2_overview) and [prompting](https://docs.bfl.ai/flux_2/flux2_text_to_image)
- Azure [BFL pricing](https://azure.microsoft.com/en-in/pricing/details/ai-foundry-models/black-forest-labs/)
- Azure [GPT Image API](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/dall-e)
- Azure [future fal video models](https://learn.microsoft.com/en-us/azure/foundry/how-to/fal-ai-models/enable-fal-models)
