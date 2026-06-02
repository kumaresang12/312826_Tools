# reinvention-ai-kafka

Reusable Kafka producer package for all Reinvention AI modules (tools, canvas, control-tower, etc.).

## Install

This package lives inside the same monorepo under `packages/reinvention-ai-kafka/`.

### Option A — Local development (relative path)

Add to your module's `requirements.txt` (path is relative to that module's folder):

```
reinvention-ai-kafka @ file:../reinvention-ai-kafka
```

Then from inside your module folder (e.g. `packages/tools/`):

```bash
pip install -r requirements.txt
```

### Option B — CI/CD or deployed environments (git subdirectory)

When the monorepo is pushed to GitHub, use the subdirectory syntax:

```
reinvention-ai-kafka @ git+https://github.com/your-org/312826_Reinvention.AI.git@main#subdirectory=packages/reinvention-ai-kafka
```

To pin to a specific tag (recommended for stability):

```
reinvention-ai-kafka @ git+https://github.com/your-org/312826_Reinvention.AI.git@v0.1.0#subdirectory=packages/reinvention-ai-kafka
```

## Usage

```python
from event_library import send_event, EventContext, event_context_from_jwt

await send_event(
    event_type="tools.tool.invoked",
    context=EventContext(
        tenant_id="tenant-abc",
        user_id="u-123",
    ),
    payload={"tool": "my_tool"},
)
```

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `KAFKA_BOOTSTRAP_SERVERS` | `localhost:9092` | Kafka broker address |
| `KAFKA_TOPIC_PREFIX` | `events` | Topic prefix |

## Package Structure

```
event-library/
├── pyproject.toml
├── README.md
└── src/
    └── event_library/
        ├── __init__.py          # send_event, EventContext, KafkaEvent, event_context_from_jwt
        ├── event_service.py     # KafkaEventService
        ├── publish_service.py   # KafkaPublishService (low-level)
        └── config.py            # Settings (KAFKA_BOOTSTRAP_SERVERS, KAFKA_TOPIC_PREFIX)
```
