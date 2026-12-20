## ADDED Requirements

### Requirement: Agent model routing prefers a local provider with cloud fallback
The gateway's agent model configuration SHALL register a local, machine-hosted
model provider and SHALL set it as `agents.defaults.model.primary`. The
existing cloud providers SHALL remain configured as `agents.defaults.model.fallbacks`,
walked in the same per-model chain-on-failure manner already used for cloud
provider daily-budget exhaustion. Switching which provider is primary MUST
require only configuration changes, not new fallback/retry mechanisms.

#### Scenario: Local model answers normally
- **WHEN** the local provider is reachable and answers a turn
- **THEN** the agent's reply is served by the local model, with no fallback invoked

#### Scenario: Local model is unreachable
- **WHEN** the configured local provider's endpoint refuses the connection or times out
- **THEN** the gateway falls through to the next model in `agents.defaults.model.fallbacks`, the same way an exhausted cloud provider's budget already triggers fallback

#### Scenario: Demoting rather than removing existing providers
- **WHEN** a local provider becomes primary
- **THEN** every previously-configured cloud provider remains registered and reachable as a fallback, and none is deleted from `models.providers`

### Requirement: Deploy proves the configured primary model specifically serves a turn
The deploy-time assertion that a model serves a turn SHALL verify the
**configured primary** model by name, not merely that some model in the
fallback chain answered. The assertion SHALL also measure the primary model's
actual context window and fail the deploy if it is smaller than the
configured turn-size ceiling (see: Agent turn size stays within the
configured model's limits).

#### Scenario: Primary model fails silently behind a working fallback
- **WHEN** the deploy's turn-check would otherwise pass because a fallback model answered
- **THEN** the deploy fails and names the primary model as the one that did not answer, rather than reporting success

#### Scenario: Primary model's context window is too small
- **WHEN** the configured primary model's measured context window is smaller than the deployment's configured turn-size ceiling
- **THEN** the deploy fails naming both numbers, rather than deferring the failure to the first real oversized turn
