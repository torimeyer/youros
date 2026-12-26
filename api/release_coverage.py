"""Require a test report for each selected item in a release chunk."""
from collections import Counter

pending = Counter()


def pytest_collection_finish(session):
    pending.update(item.nodeid for item in session.items)


def pytest_runtest_logreport(report):
    if report.when == 'call' or (report.when == 'setup' and not report.passed):
        pending[report.nodeid] -= 1


def pytest_sessionfinish(session, exitstatus):
    missing = sorted(pending.elements())
    if missing:
        for nodeid in missing:
            print(f'MISSING {nodeid}')
        session.exitstatus = 1
