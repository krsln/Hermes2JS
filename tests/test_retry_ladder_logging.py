"""`RetryLadder._attempt` swaps the package logger's handlers for the length of one attempt (F-404)."""
import logging
import threading

from hermes_decompiler.backend.runtime.RetryLadder import RetryLadder


class _Ladder(RetryLadder):
    def __init__(self, name, inside, release):
        self.name, self.inside, self.release = name, inside, release

    def _generate_js(self, verbose, raw, creator_facts, duplicate_returns, labeled_exits=False):
        logging.getLogger("hermes_decompiler.x").warning("from %s", self.name)
        self.inside.set()
        self.release.wait(0.5)
        return [], None


def test_two_attempts_on_two_threads_leave_the_logger_as_they_found_it():
    package_logger = logging.getLogger("hermes_decompiler")
    before = (package_logger.handlers[:], package_logger.propagate)
    a_inside, b_inside, release = threading.Event(), threading.Event(), threading.Event()
    a, b = _Ladder("a", a_inside, release), _Ladder("b", b_inside, release)
    results = {}

    def run(key, ladder):
        results[key] = ladder._attempt(False, False, None, False)

    first = threading.Thread(target=run, args=("a", a))
    second = threading.Thread(target=run, args=("b", b))
    first.start()
    a_inside.wait(1)
    second.start()
    b_inside.wait(0.2)  # without a lock the second attempt starts now, on top of the first one's swap
    release.set()
    first.join()
    second.join()

    assert (package_logger.handlers, package_logger.propagate) == before
    assert [r.getMessage() for r in results["a"][4]] == ["from a"]
    assert [r.getMessage() for r in results["b"][4]] == ["from b"]
