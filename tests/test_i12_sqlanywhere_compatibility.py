"""Offline guard for the SQL Anywhere CTE name observed in I12."""
import re
from test_i9_failure_stages import load


def test_query_avoids_work_reserved_identifier():
    query = load('diagnose_aso_sources').QUERY
    assert not re.search(r'\bwork\b', query, re.IGNORECASE)
    assert re.search(r'\btrabalhadores\s+AS\s*\(', query, re.IGNORECASE)
    assert query.count('?') == 2
