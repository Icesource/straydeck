"""关闭子卡必须删掉它的 Layer-1 summary,否则装配器在 session 墓碑的时间窗被
绕过后会把它重铸成卡 —— 且父链接已删 → 升到主卡层(用户报的「关掉子卡却跑到
主卡层级」)。
Run: python3 tests/test_subcard_close_summary.py
"""
import importlib.util
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
_spec = importlib.util.spec_from_file_location("serve", os.path.join(REPO, "bin", "serve.py"))
serve = importlib.util.module_from_spec(_spec)
try:
    _spec.loader.exec_module(serve)
except SystemExit:
    pass
import _subcard_api  # noqa: E402


def test_drop_summary_unlinks_then_noop():
    _subcard_api.install(serve)
    with tempfile.TemporaryDirectory() as d:
        orig = serve.SUMMARIES_DIR
        try:
            serve.SUMMARIES_DIR = __import__("pathlib").Path(d)
            sid = "abc12345-dead-beef"
            f = serve.SUMMARIES_DIR / f"{sid}.md"
            f.write_text("# 子卡总结\n")
            assert f.exists()
            _subcard_api._drop_summary(sid)
            assert not f.exists(), "close 应删掉 summary,装配器才无素材重铸"
            _subcard_api._drop_summary(sid)          # 再删一次:不存在也不报错
            _subcard_api._drop_summary("no-such-sid")  # 不存在的 sid:静默
        finally:
            serve.SUMMARIES_DIR = orig


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in fns:
        try:
            fn(); print(f"  ok   {fn.__name__}")
        except Exception as e:
            failed += 1; print(f"  FAIL {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
