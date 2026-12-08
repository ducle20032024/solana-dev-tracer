import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import os  # noqa: E402

os.environ.setdefault("DEV_TRACER_NO_AUTO_LOG", "1")
os.environ.setdefault("DEV_TRACER_NO_MIGRATE", "1")  # v20.8.1: test không chuyển đổi flag_rules.json thật của người dùng  # v20.3: test không tự tạo logs/run_*.log

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_rpc_stop():
    """v19.1c: trạng thái dừng RPC là toàn cục -> xoá trước/sau mỗi test."""
    from tracer import rpc as _r
    _r.STOP["reason"] = ""
    _r.reset_shared_limiters()  # v20.8: bộ giới hạn dùng chung cả tiến trình
    saved = dict(_r.RPC_POLICY)
    yield
    _r.STOP["reason"] = ""
    _r.RPC_POLICY.clear()
    _r.RPC_POLICY.update(saved)


@pytest.fixture(autouse=True)
def _reset_v20_budget():
    """v20: quỹ credit là toàn cục -> tắt trước/sau mỗi test."""
    from tracer import rpc as _r
    _r.BUDGET.update(limit=0.0, base=0.0, label="")
    _r.DEV_BUDGET.update(limit=0.0, base=0.0, label="")
    _r.set_credit_hook(None)
    yield
    _r.BUDGET.update(limit=0.0, base=0.0, label="")
    _r.DEV_BUDGET.update(limit=0.0, base=0.0, label="")  # v20.1
    _r.set_credit_hook(None)
    _r.set_credit_weights({})


# v20 (review M7): thiếu dữ liệu mẫu (gói zip thiếu tests/fixtures, template, vendor…) -> BỎ QUA test thay vì báo lỗi




# public repo: trace.main() creates the user's own files from *.example (ensure_user_files); remove the ones a test run created
_USER_FILES = ["dev_wallets.json", "flags.csv", "watch.txt", "flag_rules.json", "data/custom_labels.json"]
_ROOT = Path(__file__).resolve().parents[1]
_PRE_EXISTING = {u for u in _USER_FILES if (_ROOT / u).exists()}


def pytest_sessionfinish(session, exitstatus):
    for u in _USER_FILES:
        if u not in _PRE_EXISTING:
            (_ROOT / u).unlink(missing_ok=True)
