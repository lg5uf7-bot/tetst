> [!{{status_callout}}]
> **{{status_emoji}} {{status_upper}} · {{started_date}}**
>
> {{system_label}} · `{{workflow_name}}` · Trigger: `{{trigger_type}}` · **{{duration_seconds}}s**
>
> {{github_run_link}}

**Run window (UTC)** · {{started_at}} → {{finished_at}}

## What needs attention

{{errors_section}}

## What the pipeline did

{{data_summary_table}}

## Model usage & limits

| Successful calls | Failed calls | Rate limits (429) | Timeouts |
| -- | -- | -- | -- |
| {{llm_ok}} | {{llm_failed}} | {{rate_limit_hits}} | {{timeout_hits}} |

| Prompt tokens | Completion tokens | Total tokens |
| -- | -- | -- |
| {{prompt_tokens}} | {{completion_tokens}} | {{total_tokens}} |

**Router models:** {{router_models}}

+++ Per-model breakdown

{{models_table}}

+++

## External service health

{{tools_table}}

## Startup execution trace

+++ All startups · per-startup results

{{startups_table}}

+++
