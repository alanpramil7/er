# Keep identity authority in PostgreSQL and search in OpenSearch

PostgreSQL is the authoritative store for canonical identity, temporal assignments, evidence, decisions, constraints, stewardship, and outbox events. OpenSearch contains only versioned, rebuildable search projections because lexical retrieval needs different indexing and availability characteristics, while identity mutations require transactional constraints and auditable history.
