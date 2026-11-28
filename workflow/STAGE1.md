# Workflow stage 1

This stage freezes the workflow boundary and implements leave input parsing.

## Public modules

- `api.py`: exports `parse_leave_message(message, context)` and an explicit
  `transition(state, command, engine_api)` scaffold.
- `contracts.py`: result codes, event states, invitation states, and response
  envelope builders.
- `engine_api.py`: the injected methods `validate_assignment`,
  `find_candidates`, `calculate_metrics`, and `solve_gaps`.
- `mock_engine.py`: deterministic, side-effect-free test implementation.
- `parser.py`: structured and Chinese/ASCII text parsing, missing-field
  questions, date/time validation, and safe model fallback.
- `llm_client.py`: optional standard-library OpenAI-compatible client,
  configured only through environment variables.
- `.env.example`: non-secret configuration template.

When `WORKFLOW_LLM_API_KEY` (or `OPENAI_API_KEY`) is present, the parser
automatically creates the OpenAI-compatible client. Without a key it never
makes a network request. A timeout or malformed response falls back to
structured questions; callers may set `model_required=True` to surface
`MODEL_UNAVAILABLE` explicitly.

## Test

```powershell
python -m unittest discover -s workflow/tests -v
python -m unittest -v
```

The transition entry point now implements leave submission, candidate replies,
approval, confirmed transfer, refresh, idempotency, version checks, and the
A01-A10 demonstration scenarios.

