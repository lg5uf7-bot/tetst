# HF Space 1: Jevos-v5 (`feder-cr/jev`)

- Base model: `feder-cr/jevos-v5` (Qwen3-4B fine-tuned SystemOne classifier/router) running via OpenVINO INT4 on CPU (`POST /v1/systemone`).
- Used **only** for `<90%` ambiguous classifications where deterministic code normalizers return `None`:
  - Startup: `primary_category`, `ai_tier`, `business_model`, `pricing_model`
  - Job (only unresolved subset): `role_family`, `seniority`, `workplace_type`
- Low-confidence answers (`min(confidence) < 0.45`) are automatically routed to `classification_route = "review"`.
