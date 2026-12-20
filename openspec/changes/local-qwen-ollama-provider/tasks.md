## 1. Local model setup (native macOS, not Docker)

- [ ] 1.1 Install Ollama natively on the Mac (`brew install ollama` or the macOS app) and start it as a persistent service (`brew services start ollama`), so it survives logout/reboot — verify with `brew services list` showing it `started`.
- [ ] 1.2 Pull a quantized `qwen3:14b` tag and record which quantization was chosen and why (see 2.1 before committing to one) — verify with `ollama list` showing the model.
- [ ] 1.3 Verify Metal acceleration is actually in use, not a silent CPU fallback — verify by checking Ollama's own startup log for a Metal/GPU backend line while running a prompt, and confirm generation speed is consistent with GPU inference (tokens/sec, not a CPU-bound rate).
- [ ] 1.4 Verify the OpenAI-compatible endpoint directly with a plain completion — `curl http://localhost:11434/v1/chat/completions` with a simple message — before wiring anything into the gateway.
- [ ] 1.5 Verify tool-calling specifically against the same endpoint, using a tool schema shaped like one of `claims__*` (the gateway's actual MCP tool surface) — confirm the model returns a well-formed `tool_calls` response, not prose describing what it would call.

## 2. Resource verification

- [ ] 2.1 Measure the chosen quantization's resident memory footprint while Ollama is running the model AND Docker Desktop is running both existing containers simultaneously — verify total memory pressure leaves real headroom on the 32GB machine, not just that the model's nominal file size fits.
- [ ] 2.2 Decide and document `OLLAMA_KEEP_ALIVE` (default unloads an idle model after ~5 minutes, adding cold-start latency to the first message after a quiet period) — verify the configured value behaves as expected by leaving the model idle past the window and timing the next request.

## 3. Gateway configuration

- [ ] 3.1 Add `models.providers.ollama` to `scripts/gateway_seed.sh`, matching the existing `groq`/`gemini` block shape: `baseUrl: "http://host.docker.internal:11434/v1"`, `api: "openai-completions"`, a placeholder `apiKey`, and the pulled model's id/context window — verify by reading the resulting config back with `oc config get models.providers.ollama` after a seed run.
- [ ] 3.2 Change `agents.defaults.model.primary` to the local model id and reorder `agents.defaults.model.fallbacks` to the existing Gemini chain plus Groq — verify by reading `agents.defaults.model` back after a seed run.
- [ ] 3.3 Confirm no existing provider entry (`groq`, `gemini`) was removed or altered — verify with a diff of `oc config get models.providers` before and after this change.

## 4. Preflight extension

- [ ] 4.1 Extend `scripts/gateway_preflight.py`'s "model serves a turn" check to specifically target the configured primary model by name (not accept any model in the chain answering) — verify by temporarily misconfiguring the primary to an invalid model id and confirming the preflight fails naming it, then restoring the correct config.
- [ ] 4.2 Add a context-window assertion comparing the primary model's measured/configured context window against the existing turn-size ceiling (`openclaw-gateway-runtime`'s turn-size requirement) — verify by reading the check's output against the real measured numbers from task 1.5/2.1.

## 5. Deploy and live verification

- [ ] 5.1 Redeploy via the existing sequence (stop gateway → re-seed → `up -d` → preflight) and confirm the deploy reports the primary model as `ollama/qwen3:14b` — verify via the deploy's own printed summary and `/health`-equivalent output.
- [ ] 5.2 Send a real Telegram message that requires a tool call (e.g. `/actions` or a free-chat claim question) and confirm it is answered by the local model — verify by checking whichever mechanism reports which model answered (resolve design.md's open question on this first; if no such disclosure exists, note it as a follow-up rather than assuming silently-correct behavior).
- [ ] 5.3 Force a local-model failure (stop the Ollama service) and confirm the gateway falls through to the cloud fallback chain rather than failing the turn outright — verify with a real Telegram message sent while Ollama is stopped, then restart Ollama and confirm primary is used again on the next message.

## 6. Documentation and rollback readiness

- [ ] 6.1 Document the new local dependency (Ollama must be running for the primary model to serve) in `docs/gateway-deploy.md`'s "what cannot be asserted" section or equivalent — verify by reading it back as a new reader would.
- [ ] 6.2 Document the one-line rollback (`agents.defaults.model.primary` back to `gemini/gemini-2.5-flash`, redeploy) — verify by actually performing the rollback once in a test run and confirming the deploy succeeds on the cloud-only chain.
