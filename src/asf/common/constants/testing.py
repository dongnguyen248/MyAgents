"""Constants for selecting test execution scope."""

PYTEST_SAFE_SELECTION_FLAGS = frozenset({"-q", "-v", "-x", "--disable-warnings"})
PYTEST_NO_TESTS_EXIT_CODE = 5
TARGETED_TEST_SCOPE = "targeted generated tests"
FALLBACK_TEST_SCOPE = "configured suite after targeted tests collected nothing"
