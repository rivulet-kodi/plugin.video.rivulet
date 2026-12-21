"""lib/ui/dependencies.py: one shared instance even for concurrent first calls."""
import threading
import time

from tests.kodistubs import install_kodi_stubs


def test_concurrent_first_calls_build_one_store(monkeypatch):
    with install_kodi_stubs(reload=('lib.ui.compat', 'lib.ui.dependencies')) as ctx:
        dependencies = ctx.dependencies
        built = []

        class SlowStore:
            def __init__(self, _profile):
                time.sleep(0.05)
                built.append(self)

        monkeypatch.setattr(dependencies, 'Store', SlowStore)
        got = []
        threads = [threading.Thread(target=lambda: got.append(dependencies.get_store())) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert len(built) == 1
        assert all(store is built[0] for store in got)
