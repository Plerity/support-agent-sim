# Security

## Reporting a problem

Please report a suspected vulnerability privately, through this repository's
"Report a vulnerability" button (GitHub private vulnerability reporting), and
not in a public issue.

Never paste a real credential or a real customer conversation into an issue,
a pull request or a report. To show a failure, use the synthetic scenarios and
recorded traces in this repository.

## What this project does and does not protect

`support-agent-sim` is an evaluation harness. It is not a product to put in
front of customers, and its policy check is a test fixture, not a security
control.

- **Network.** The code opens a connection only when you run `run` or `judge`.
  `AnthropicClient` sends the system prompt, the conversation, the tool schemas
  and your key (header `x-api-key`) to `https://api.anthropic.com` (plain `http`
  is refused except for the hosts `localhost`, `127.0.0.1` and `::1`). `OllamaClient` sends the same
  without a key to the address you pass in `--ollama-url`. `report`, `demo`,
  `verify-replay` and `generate` open no network connection and call no model. The
  test suite runs offline.
- **Credentials.** The key is read from the `ANTHROPIC_API_KEY` environment
  variable and held in memory. It is never written to a trace, a manifest or a
  log. Error messages carry the HTTP status and the host name only, never a
  request or response body. Pass the key through your environment or a secret
  manager, not on a command line.
- **Files.** `run` writes under the run directory you give it (`manifest.json`
  and one trace per conversation); `judge` appends `tone.jsonl` there;
  `report` writes under `results/`. Traces contain the full text of both sides
  of every conversation and every tool call. If you point the harness at real
  customer text, treat the traces as personal data.
- **Untrusted text.** The simulated customer is model output and is shown to the
  agent under test; some scenarios put injection attempts in it on purpose. The
  agent's tools act only on an in-memory SQLite database built from the
  scenario, so a successful injection can change nothing outside that database.
- **Spend.** `--max-usd` is a cap on an *estimate* made from the per-million-token
  rates written in `models.py`. Check the rates against your own invoice.

## Supported versions

The latest release.
