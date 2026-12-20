## Context

The gateway's agent model is configured entirely through its own config store,
written pre-boot by `scripts/gateway_seed.sh` via `oc config set` — this is how
`groq` and `gemini` already exist as custom OpenAI-compatible provider entries
(`models.providers.<name>`), with `agents.defaults.model.primary`/`.fallbacks`
selecting the active chain (`docker-compose.yml`, `scripts/gateway_seed.sh`
lines ~104-157). None of this is code this repo owns — the gateway image
(`ghcr.io/openclaw/openclaw:latest`) implements the provider/model/fallback
mechanics; this repo only supplies configuration. See proposal.md for why.

The Mac in question is an M1 Max, 32GB unified memory, currently running
Docker Desktop (hosting the `app` and `gateway` containers) alongside whatever
Ollama would run as.

## Goals / Non-Goals

**Goals:**
- Qwen3-14B, run locally with GPU acceleration, becomes `agents.defaults.model.primary`.
- The existing cloud chain (Gemini's 4 models, Groq) survives intact as fallback —
  demoted, not deleted — reusing ADR-0017's existing per-model fallback mechanism.
- The deploy's existing "model serves a turn" assertion (`gateway_preflight.py`)
  is extended to prove the *local* model specifically, not just *a* model.

**Non-Goals:**
- No change to `app/openclaw/llm.py` / the `llm-backend` capability (confirmed
  out of scope with Justin).
- Not attempting GPU passthrough into a container — see Decision 1.
- Not building new fallback/retry logic — the gateway's existing chain-walking
  is reused as-is; this change only supplies a new provider entry and reorders
  the chain.

## Decisions

### 1. Ollama runs natively on macOS, not in a container
Docker Desktop on Apple Silicon runs Linux containers inside a VM with no Metal
GPU passthrough. A containerized Ollama would fall back to CPU-only inference —
for a 14B model, the difference between usable and impractically slow. Running
Ollama as a native macOS process gets Metal acceleration via its Metal/llama.cpp
backend, and the two existing containers still reach it over Docker Desktop's
`host.docker.internal` DNS name — no compose service, no network change.

**Alternative considered**: run llama.cpp's own server binary directly instead of
Ollama. Rejected — Ollama already wraps model pulling/quantization variants and
exposes an OpenAI-compatible `/v1/chat/completions` endpoint out of the box,
which is exactly the shape `models.providers.*` already expects (same shape as
the existing `groq`/`gemini` entries). Less to hand-roll for the same result.

**Alternative considered**: LM Studio's local server. Rejected — Ollama installs
as a background service (`brew services start ollama`) that survives reboots and
logouts with no GUI dependency; that matters here because this is meant to be
the *primary* model, not a manually-launched dev tool.

### 2. Register Ollama as a `models.providers` entry, reuse the existing fallback chain
No new mechanism: `models.providers.ollama = {"baseUrl": "http://host.docker.internal:11434/v1", "api": "openai-completions", "apiKey": "ollama", "models": [{"id": "qwen3:14b", ...}]}` in `gateway_seed.sh`, same shape as the existing `groq`/`gemini` blocks. `agents.defaults.model.primary` becomes `"ollama/qwen3:14b"`; `agents.defaults.model.fallbacks` becomes the current Gemini chain plus Groq, in that order. Ollama does not check the API key; a placeholder value is supplied because the config schema requires the field.

This is the same "provider swap is config, not code" principle ADR-0009 already
established for the app's `llm.py` — the gateway happens to have its own,
independent instance of the same idea.

### 3. Quantization: measure before committing, don't default silently
Full-precision Qwen3-14B is ~28-30GB — too large to share a 32GB machine with
macOS, Docker Desktop's VM (hosting two live containers), and everything else
running. A quantized variant (Ollama's default pull is typically Q4_K_M, ~9GB)
leaves real headroom, but the exact tag and its measured resident memory under
concurrent Docker Desktop + model load must be verified on this specific
machine before being trusted, per this repo's existing "verify against real
data" discipline (CLAUDE.md) — not assumed from the model's nominal size.

### 4. Preflight gains a local-model-specific assertion, not just "a model answers"
`gateway_preflight.py`'s existing turn check (`model serves a turn`) currently
proves *some* model in the chain answers. This change adds an explicit check
that the *primary* (local) model specifically answers — a chain that silently
falls through to Gemini on every request would otherwise pass the existing
check while defeating the entire point of this change. The check also measures
the local model's actual context window (Ollama's `num_ctx` is configured
per-model and is not guaranteed to match Gemini's/Groq's) against the existing
turn-size ceiling requirement in `openclaw-gateway-runtime`.

## Risks / Trade-offs

- **[New hard dependency: the primary model now requires this specific Mac to
  be awake, with Ollama running]** → Mitigation: this is exactly what the
  fallback chain exists for (ADR-0017's mechanism, reused as-is) — a
  connection-refused or timeout to `host.docker.internal:11434` should fall
  through to Gemini the same way a Groq daily-budget exhaustion already does.
  Verify live once deployed (see Open Questions) rather than assuming the
  chain-walk trigger set covers this failure mode identically to a cloud 4xx/5xx.

- **[14B local model is meaningfully weaker at tool-calling reliability than
  the 70B-class Groq model or Gemini currently in the chain]** → Mitigation:
  the extended preflight check (Decision 4) tests an actual tool-call-shaped
  request, not a plain completion, before trusting the model as primary. Treat
  early live tool-calling failures as expected discovery, not a regression to
  immediately revert — but watch for them explicitly rather than assuming
  parity with the cloud models it's replacing.

- **[Memory pressure from three concurrent consumers of 32GB: macOS, Docker
  Desktop's VM, the loaded model]** → Mitigation: Decision 3's measurement step,
  plus checking whether Docker Desktop's VM memory allocation needs to be
  reduced to leave headroom.

- **[Ollama's default keep-alive unloads an idle model (~5 min default),
  adding cold-start latency to the first message after a quiet period]** →
  Mitigation: set `OLLAMA_KEEP_ALIVE` to a longer duration if first-message
  latency matters for a single-user assistant; otherwise accept it as a known,
  explicit trade-off rather than an unexplained slow reply.

- **[Silent degradation is invisible unless the gateway discloses which model
  in the chain actually answered]** → the app's own `llm-backend` capability
  already requires this for `llm.py` (ADR-0017); whether the *gateway's* stock
  agent does the equivalent is unverified — see Open Questions.

## Migration Plan

1. Install Ollama natively (`brew install ollama`, or the macOS app), start it
   as a service, pull the chosen `qwen3:14b` quantization tag.
2. Verify it independently before touching gateway config: `curl` its
   OpenAI-compatible endpoint directly with a tool-call-shaped request. Cheap
   to fail fast here rather than inside a full redeploy.
3. Add the `models.providers.ollama` block and the new
   `primary`/`fallbacks` values to `scripts/gateway_seed.sh`.
4. Extend `scripts/gateway_preflight.py` per Decision 4.
5. Redeploy via the existing sequence (stop gateway → re-seed → `up -d` →
   preflight) — no new deploy mechanism, this is what the seed script already
   does on every run.
6. **Rollback**: revert `agents.defaults.model.primary` to
   `"gemini/gemini-2.5-flash"` (and fallbacks to the prior chain) in
   `gateway_seed.sh`, redeploy. One config line, same as any other provider
   swap in this codebase — no data migration, nothing stateful changes.

## Open Questions

- Does the gateway's chain-walking treat a malformed/missing tool call from
  the local model as a fallback trigger, or only hard transport/HTTP failures?
  Deferrable — verify live post-deploy; doesn't change the chosen approach.
- Does the gateway's reply disclose which model in the chain actually
  answered (mirroring the app's own ADR-0017 requirement), so a silent
  degrade to Gemini is visible rather than assumed-fine? Deferrable — verify
  against the product's real behavior.
- Exact quantization tag and its measured memory footprint under real
  concurrent load on this machine — deferrable to implementation; doesn't
  change the design.
