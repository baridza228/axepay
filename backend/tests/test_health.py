def test_placeholder():
    # Integration tests run against PostgreSQL in CI; this keeps the initial
    # test package importable while infrastructure is being wired.
    assert 1 + 1 == 2
