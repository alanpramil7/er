import pytest

from company_resolver.modules.batch.spark import SparkPreflightError, check_spark_preflight

GIB = 1024**3


def test_spark_preflight_requires_optional_runtime_memory_and_bounded_local_master() -> None:
    with pytest.raises(SparkPreflightError, match="optional spark dependency group"):
        check_spark_preflight(
            master="local[4]",
            available_memory_bytes=8 * GIB,
            pyspark_available=False,
            java_available=True,
        )

    with pytest.raises(SparkPreflightError, match="at least 5 GiB"):
        check_spark_preflight(
            master="local[4]",
            available_memory_bytes=4 * GIB,
            pyspark_available=True,
            java_available=True,
        )

    with pytest.raises(SparkPreflightError, match=r"bounded as local\[N\]"):
        check_spark_preflight(
            master="local[*]",
            available_memory_bytes=8 * GIB,
            pyspark_available=True,
            java_available=True,
        )

    result = check_spark_preflight(
        master="local[4]",
        available_memory_bytes=8 * GIB,
        pyspark_available=True,
        java_available=True,
    )

    assert result.master == "local[4]"
    assert result.local_threads == 4
    assert result.available_memory_bytes == 8 * GIB
