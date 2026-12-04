import pytest

from factorlab.clickhouse import UnsafeQueryError, validate_select


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "   ",
        "DELETE FROM market",
        "SELECT 1; DROP TABLE market",
        "WITH x AS (DELETE FROM t) SELECT x",
        "WITH 1 AS x",
        "SELECT 1 FORMAT CSV",
        "SELECT 1 SETTINGS readonly=0",
        "SELECT 1 SETTINGS max_memory_usage=10000000000",
        "SELECT 1; -- trailing comment",
        "SELECT * FROM t INTO OUTFILE 'x'",
        "EXPLAIN SELECT 1",
        "SHOW TABLES",
        "SELECT 'unterminated",
        "SELECT 1 /* open comment",
    ],
)
def test_rejects_unsafe_sql(sql):
    with pytest.raises(UnsafeQueryError):
        validate_select(sql)


def test_rejects_oversized_sql():
    with pytest.raises(UnsafeQueryError, match="64 KB"):
        validate_select("SELECT '" + "x" * (64 * 1024) + "'")


def test_accepts_literals_comments_and_one_terminal_semicolon():
    assert validate_select("WITH x AS (SELECT ';' AS s) SELECT s FROM x;").endswith("x")
    assert validate_select("SELECT 'DELETE', 1 -- harmless")
    assert validate_select("select `format` from t /* SETTINGS */") == (
        "select `format` from t /* SETTINGS */"
    )


def test_system_database_names_are_allowed_but_system_statements_are_not():
    assert validate_select("SELECT name FROM system.tables WHERE database = 'market'")
    assert validate_select("SELECT * FROM SYSTEM . columns")
    with pytest.raises(UnsafeQueryError):
        validate_select("SELECT 1 FROM t WHERE x IN (SYSTEM FLUSH LOGS)")


def test_unsafe_query_error_is_a_value_error():
    assert issubclass(UnsafeQueryError, ValueError)
