

def topic_for_event_type(event_type: str) -> str:
    if event_type == "source.recorded" or event_type.startswith("source.recorded."):
        return "source-recorded"
    if event_type.startswith("canonical."):
        return "canonical-events"
    if event_type.startswith("audit."):
        return "audit-events"
    if event_type.startswith("dead_letter."):
        return "dead-letter-events"
    raise ValueError(f"no Kafka topic is configured for event type {event_type!r}")
