from concurrent.futures import ThreadPoolExecutor
import threading
import time

from tests import utils


def test_snapshot_session_lock_serializes_identical_tokens(monkeypatch, tmp_path):
    monkeypatch.setattr(utils.tempfile, "gettempdir", lambda: str(tmp_path))
    barrier = threading.Barrier(2)
    state_lock = threading.Lock()
    active = 0
    maximum_active = 0

    def use_session():
        nonlocal active, maximum_active
        barrier.wait()
        with utils._snapshot_session_lock("shared-token"):
            with state_lock:
                active += 1
                maximum_active = max(maximum_active, active)
            time.sleep(0.05)
            with state_lock:
                active -= 1

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(use_session) for _ in range(2)]
        for future in futures:
            future.result()

    assert maximum_active == 1
