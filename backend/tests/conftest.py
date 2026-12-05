import os
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

os.environ.setdefault("JWT_SECRET_KEY", "test-only-secret-key-at-least-32-bytes")


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    from rate_limit import limiter

    limiter.reset()
    yield
    limiter.reset()
