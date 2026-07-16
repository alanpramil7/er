import argparse
import os
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

import orjson

from company_resolver.adapters.postgres.batch import PostgresBatchStore
from company_resolver.config.settings import get_settings
from company_resolver.modules.batch.matching import DuckDBSplinkMatcher
from company_resolver.modules.batch.model import (
    BatchBackend,
    BatchMatcher,
    BatchRunRequest,
    BatchStore,
)
from company_resolver.modules.batch.service import BatchResolutionModule
from company_resolver.modules.batch.spark import SparkPreflightError, SparkSplinkMatcher

StoreFactory = Callable[[str], BatchStore]
MatcherFactory = Callable[[BatchBackend, str, float, str], BatchMatcher]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run proposal-only shadow entity resolution with DuckDB/Splink or Spark/Splink"
    )
    parser.add_argument("command", choices=("resolve",), nargs="?", default="resolve")
    parser.add_argument("--backend", choices=("duckdb", "spark"), default="duckdb")
    parser.add_argument("--master", default="local[4]")
    parser.add_argument("--spark-driver-memory", default=os.getenv("SPARK_DRIVER_MEMORY", "3g"))
    parser.add_argument("--database-url")
    parser.add_argument("--artifact-directory", type=Path, default=Path("artifacts/batch"))
    parser.add_argument("--run-id", type=UUID)
    parser.add_argument("--seed", type=int, default=7716)
    parser.add_argument("--assignment-threshold", type=float, default=0.95)
    parser.add_argument("--review-threshold", type=float, default=0.70)
    parser.add_argument("--ruleset-version", default="batch-ruleset-v1")
    parser.add_argument("--model-version", default="splink-fixed-v1")
    parser.add_argument("--threshold-version", default="batch-thresholds-v1")
    parser.add_argument("--normalization-version", default="normalization-v1")
    parser.add_argument("--code-version", default=os.getenv("CODE_VERSION", "development"))
    return parser


def run(
    argv: Sequence[str] | None = None,
    *,
    store_factory: StoreFactory = PostgresBatchStore,
    matcher_factory: MatcherFactory | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    arguments = build_parser().parse_args(argv)
    backend = cast(BatchBackend, arguments.backend)
    review_threshold = cast(float, arguments.review_threshold)
    matcher_builder = matcher_factory or _build_matcher
    matcher = matcher_builder(
        backend,
        cast(str, arguments.master),
        review_threshold,
        cast(str, arguments.spark_driver_memory),
    )
    try:
        matcher.preflight()
    except (SparkPreflightError, RuntimeError, ValueError) as error:
        print(f"batch preflight failed: {error}", file=sys.stderr)
        return 2

    database_url = cast(str | None, arguments.database_url) or get_settings().database_url
    request = BatchRunRequest(
        batch_run_id=cast(UUID | None, arguments.run_id) or uuid4(),
        backend=backend,
        artifact_directory=cast(Path, arguments.artifact_directory),
        ruleset_version=cast(str, arguments.ruleset_version),
        model_version=cast(str | None, arguments.model_version),
        threshold_version=cast(str, arguments.threshold_version),
        normalization_version=cast(str, arguments.normalization_version),
        code_version=cast(str, arguments.code_version),
        random_seed=cast(int, arguments.seed),
        assignment_threshold=cast(float, arguments.assignment_threshold),
        review_threshold=review_threshold,
    )
    result = BatchResolutionModule(
        store=store_factory(database_url),
        matcher=matcher,
        clock=clock,
    ).run(request)
    print(
        orjson.dumps(
            {
                "batch_run_id": str(result.batch_run_id),
                "status": result.status,
                "backend": backend,
                "snapshot_reference": result.snapshot_reference,
                "artifact_uri": result.artifact_uri,
                "proposal_count": len(result.proposals),
                "proposal_counts": result.metrics.get("proposal_counts", {}),
                "shadow_only": True,
            },
            option=orjson.OPT_SORT_KEYS,
        ).decode()
    )
    return 0


def _build_matcher(
    backend: BatchBackend,
    master: str,
    threshold: float,
    driver_memory: str,
) -> BatchMatcher:
    if backend == "duckdb":
        return DuckDBSplinkMatcher(prediction_threshold=threshold)
    return SparkSplinkMatcher(
        prediction_threshold=threshold,
        master=master,
        driver_memory=driver_memory,
    )


def main() -> None:
    raise SystemExit(run())
