import importlib
import importlib.util
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, Self, cast

from company_resolver.modules.batch.matching import DuckDBSplinkMatcher
from company_resolver.modules.batch.model import BatchSnapshot, PairMatch

_GIB = 1024**3


class _SparkContext(Protocol):
    def setLogLevel(self, level: str) -> None: ...


class _SparkSession(Protocol):
    sparkContext: _SparkContext

    def createDataFrame(self, data: object) -> object: ...

    def stop(self) -> None: ...


class _SparkBuilder(Protocol):
    def master(self, value: str) -> Self: ...

    def appName(self, value: str) -> Self: ...

    def config(self, key: str, value: str) -> Self: ...

    def getOrCreate(self) -> _SparkSession: ...


class _SparkSessionFactory(Protocol):
    builder: _SparkBuilder


class _PysparkSqlModule(Protocol):
    SparkSession: _SparkSessionFactory


class SparkPreflightError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class SparkPreflightResult:
    master: str
    local_threads: int
    available_memory_bytes: int


def check_spark_preflight(
    *,
    master: str,
    available_memory_bytes: int,
    pyspark_available: bool,
    java_available: bool,
    minimum_available_memory_bytes: int = 5 * _GIB,
    maximum_local_threads: int = 8,
) -> SparkPreflightResult:
    if not pyspark_available:
        raise SparkPreflightError(
            "Spark backend requires the optional spark dependency group: uv sync --group spark"
        )
    if not java_available:
        raise SparkPreflightError("Spark backend requires Java on PATH")
    if available_memory_bytes < minimum_available_memory_bytes:
        minimum_gib = minimum_available_memory_bytes // _GIB
        raise SparkPreflightError(
            f"Spark backend requires at least {minimum_gib} GiB available memory"
        )
    match = re.fullmatch(r"local\[(\d+)\]", master)
    if match is None:
        raise SparkPreflightError("Spark master must be bounded as local[N]")
    local_threads = int(match.group(1))
    if local_threads < 1 or local_threads > maximum_local_threads:
        raise SparkPreflightError(
            f"Spark local threads must be between 1 and {maximum_local_threads}"
        )
    return SparkPreflightResult(
        master=master,
        local_threads=local_threads,
        available_memory_bytes=available_memory_bytes,
    )


def available_memory_bytes(meminfo_path: Path = Path("/proc/meminfo")) -> int:
    for line in meminfo_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) * 1024
    raise SparkPreflightError("cannot determine available memory from /proc/meminfo")


class SparkSplinkMatcher:
    @property
    def backend(self) -> Literal["spark"]:
        return "spark"

    def __init__(
        self,
        *,
        prediction_threshold: float,
        master: str,
        driver_memory: str = "3g",
        memory_reader: Callable[[], int] = available_memory_bytes,
    ) -> None:
        if not 0.0 <= prediction_threshold <= 1.0:
            raise ValueError("prediction threshold must be between zero and one")
        self._prediction_threshold = prediction_threshold
        self._master = master
        self._driver_memory = driver_memory
        self._memory_reader = memory_reader

    def preflight(self) -> None:
        check_spark_preflight(
            master=self._master,
            available_memory_bytes=self._memory_reader(),
            pyspark_available=importlib.util.find_spec("pyspark") is not None,
            java_available=shutil.which("java") is not None,
        )

    def match(self, snapshot: BatchSnapshot, *, random_seed: int) -> tuple[PairMatch, ...]:
        del random_seed
        if len(snapshot.records) < 2:
            return ()
        self.preflight()

        from splink import Linker, SparkAPI  # pyright: ignore[reportUnknownVariableType]

        pyspark_sql = cast(_PysparkSqlModule, importlib.import_module("pyspark.sql"))
        spark = (
            pyspark_sql.SparkSession.builder.master(self._master)
            .appName("company-resolver-shadow-batch")
            .config("spark.driver.memory", self._driver_memory)
            .config("spark.sql.shuffle.partitions", "8")
            .getOrCreate()
        )
        spark.sparkContext.setLogLevel("WARN")
        try:
            rows = [DuckDBSplinkMatcher.record_to_row(record) for record in snapshot.records]
            input_frame = cast(Any, spark.createDataFrame(rows))
            linker = Linker(  # pyright: ignore[reportUnknownVariableType, reportCallIssue]
                input_frame,
                DuckDBSplinkMatcher.settings(),
                SparkAPI(spark_session=spark),  # pyright: ignore[reportUnknownVariableType]
                set_up_basic_logging=False,
            )
            prediction_frame = linker.inference.predict(  # pyright: ignore[reportUnknownMemberType]
                threshold_match_probability=self._prediction_threshold
            )
            raw_rows: list[dict[str, Any]] = prediction_frame.as_record_dict()  # pyright: ignore[reportUnknownMemberType]
            matches = tuple(DuckDBSplinkMatcher.pair_match(row) for row in raw_rows)
            return tuple(
                sorted(matches, key=lambda item: (item.left_record_key, item.right_record_key))
            )
        finally:
            spark.stop()
