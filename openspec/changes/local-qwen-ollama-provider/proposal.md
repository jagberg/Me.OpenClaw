## Why

The gateway's live Telegram agent runs on Gemini (`gemini/gemini-2.5-flash`, with a
Gemini-only fallback chain) because Groq blocks this network. Every turn leaves the
machine to a cloud provider, and every free-tier daily cap is a real outage risk this
repo has already hit twice (ADR-0009, ADR-0017). Justin has a MacBook M1 Max with 32GB
of unified memory sitting idle for this — enough to run Qwen3-14B locally with Metal
acceleration — and wants the gateway's agent to use it as the primary model, falling
back to the existing cloud providers only when the local model is unavailable or
fails. This also keeps claim/PII content on-device for the common case instead of
leaving the machine on every turn.

## What Changes

- Run Ollama **natively on macOS** (not inside Docker) so inference uses Metal GPU
  acceleration — Docker Desktop on Apple Silicon has no GPU passthrough to Linux
  containers, so a containerized Ollama would be CPU-only.
- Register Ollama as a new custom OpenAI-compatible provider in the gateway's
  pre-boot seed (`scripts/gateway_seed.sh`), reachable from the container at
  `http://host.docker.internal:11434/v1`, alongside the existing `groq`/`gemini`
  provider entries.
- Set `agents.defaults.model.primary` to the local Qwen3-14B model. Existing models
  (currently Gemini's 4-model chain, Groq as a further fallback) become secondary —
  demoted, not removed, using the same per-model fallback chain mechanism ADR-0017
  already established for cloud-model exhaustion.
- Extend `scripts/gateway_preflight.py`'s "model serves a turn" check to verify the
  *local* model actually answers before it is trusted as primary, and measure its
  real context window against the existing turn-size ceiling requirement — Ollama's
  effective context length is configured per-model and is not guaranteed to match
  Gemini's or Groq's.
- Document the failure mode this introduces that cloud-only primaries didn't have:
  the primary model now depends on this specific Mac being awake with Ollama
  running, not just on network+API-key availability.
- **Not in scope**: the Python app's own `llm.py` seam (`app/openclaw/llm.py`,
  used for invoice/vet-detection extraction and the app's pre-cutover chat path)
  is unchanged — it keeps using Groq/Gemini/OpenAI exactly as configured today.

## Capabilities

### New Capabilities
(none)

### Modified Capabilities
- `openclaw-gateway-runtime`: the agent's model-routing configuration gains a
  local-first primary with cloud fallback, and the deploy-time assertions that
  currently prove a *cloud* model serves a turn are extended to prove the
  *local* one does too, including its context-window ceiling.

## Impact

- **Code/config**: `scripts/gateway_seed.sh` (new `models.providers.ollama` entry,
  changed `agents.defaults.model.primary`/`.fallbacks`), `scripts/gateway_preflight.py`
  (turn-check and context-window assertions extended to cover the local model),
  `docs/gateway-deploy.md` / `README.md` (document the new local dependency).
- **Infrastructure**: Ollama installed and run natively on the Mac (host process,
  not a compose service); no changes to `docker-compose.yml`'s services or network.
- **Operational**: the gateway's agent now has a hard local dependency (Ollama
  process + loaded model) it didn't have before; this needs to be visible on
  `/health` and in the deploy's failure reporting, not just in the fallback chain's
  silent-degradation note (ADR-0017's "the reply discloses which model answered").
- **Out of scope**: `app/openclaw/llm.py` / `llm-backend` capability, the app's own
  extraction pipeline, and anything in `app/data`.
