"""Source conformance for the nse provider (factorlab.testkit.source_conformance).

These fail until real captures are recorded under tests/fixtures/fundamentals.filings/
(docs/architecture/07 §13.1): a provider does not ship without them.
"""

from factorlab.testkit.source_conformance import conformance_tests

globals().update(conformance_tests("nse"))
