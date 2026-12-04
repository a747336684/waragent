"""最小测试运行器（配合 tools/stub/pytest.py）。

支持：conftest 与模块级 fixture（function/module/session 作用域、autouse、
生成器 fixture）、monkeypatch/tmp_path 内置 fixture、parametrize、skip。
用法：python3 tools/run_tests.py [文件名片段 ...]
"""
from __future__ import annotations

import importlib.util
import inspect
import itertools
import os
import sys
import tempfile
import traceback
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND / "tools" / "stub"))
sys.path.insert(0, str(BACKEND))

import pytest  # noqa: E402  (桩)

TESTS_DIR = BACKEND / "tests"


def load_module(path: Path, name: str):
    # tests/ 没有 __init__.py，但 Python 3 把它当命名空间包。必须用
    # "tests.xxx" 这种包内名字导入，否则测试里的
    # from ._step8_helpers import ... 会报 "no known parent package"。
    return importlib.import_module(name)


def collect_fixtures(mod):
    out = {}
    for n in dir(mod):
        f = getattr(mod, n)
        if callable(f) and getattr(f, "_is_fixture", False):
            out[getattr(f, "_fixture_name", n)] = f
    return out


class Runner:
    def __init__(self):
        self.session_cache = {}
        self.passed = self.failed = self.skipped = 0
        self.failures = []

    def resolve(self, fname, fixtures, cache, finalizers, seen=()):
        if fname in cache:
            return cache[fname]
        if fname == "monkeypatch":
            mp = pytest.MonkeyPatch()
            finalizers.append(mp.undo)
            cache[fname] = mp
            return mp
        if fname in ("tmp_path", "tmpdir"):
            d = tempfile.mkdtemp()
            cache[fname] = Path(d)
            return cache[fname]
        if fname not in fixtures:
            raise KeyError("unknown fixture: " + fname)
        if fname in seen:
            raise RuntimeError("fixture cycle: " + fname)
        f = fixtures[fname]
        scope = getattr(f, "_fixture_scope", "function")
        if scope == "session" and fname in self.session_cache:
            return self.session_cache[fname]
        kwargs = {
            p: self.resolve(p, fixtures, cache, finalizers, seen + (fname,))
            for p in inspect.signature(f).parameters
        }
        if inspect.isgeneratorfunction(f):
            gen = f(**kwargs)
            val = next(gen)
            finalizers.append(lambda g=gen: _drain(g))
        else:
            val = f(**kwargs)
        cache[fname] = val
        if scope == "session":
            self.session_cache[fname] = val
        return val

    def run_file(self, path: Path, conftest_fixtures):
        modname = "tests." + path.stem
        try:
            mod = load_module(path, modname)
        except pytest.Skipped as e:
            print("  SKIP MODULE %s (%s)" % (path.name, e))
            self.skipped += 1
            return
        except Exception:
            self.failed += 1
            self.failures.append((path.name, "<import>", traceback.format_exc()))
            print("  ERROR importing %s" % path.name)
            return

        fixtures = dict(conftest_fixtures)
        fixtures.update(collect_fixtures(mod))
        autouse = [
            n for n, f in fixtures.items()
            if getattr(f, "_fixture_autouse", False)
        ]
        module_cache, module_fin = {}, []

        tests = [
            (n, getattr(mod, n)) for n in dir(mod)
            if n.startswith("test_") and callable(getattr(mod, n))
            and inspect.isfunction(getattr(mod, n))
        ]
        for name, fn in sorted(tests):
            marks = getattr(fn, "_pytest_marks", [])
            if any(m[0] in ("skip",) for m in marks):
                self.skipped += 1
                continue
            param_sets = [None]
            pnames = None
            for mname, margs, mkw in marks:
                if mname == "parametrize":
                    pnames = [
                        s.strip() for s in (
                            margs[0].split(",") if isinstance(margs[0], str)
                            else margs[0]
                        )
                    ]
                    param_sets = list(margs[1])
            for pset in param_sets:
                self.run_one(
                    path, name, fn, fixtures, autouse,
                    module_cache, module_fin, pnames, pset,
                )
        for fin in reversed(module_fin):
            try:
                fin()
            except Exception:
                pass

    def run_one(self, path, name, fn, fixtures, autouse,
                module_cache, module_fin, pnames, pset):
        cache, fin = {}, []
        for k, v in module_cache.items():
            cache[k] = v
        params = {}
        if pnames is not None:
            vals = pset if isinstance(pset, (tuple, list)) else (pset,)
            params = dict(zip(pnames, vals))
        label = name + ("[%s]" % (params,) if params else "")
        try:
            for a in autouse:
                self.resolve(a, fixtures, cache, fin)
            kwargs = {}
            for p in inspect.signature(fn).parameters:
                if p in params:
                    kwargs[p] = params[p]
                else:
                    kwargs[p] = self.resolve(p, fixtures, cache, fin)
            fn(**kwargs)
            self.passed += 1
        except pytest.Skipped as e:
            self.skipped += 1
        except Exception:
            self.failed += 1
            self.failures.append((path.name, label, traceback.format_exc()))
        finally:
            for f in reversed(fin):
                try:
                    f()
                except Exception:
                    pass
            for k, v in cache.items():
                f2 = fixtures.get(k)
                if f2 is not None and getattr(f2, "_fixture_scope", "function") == "module":
                    module_cache[k] = v


def _drain(gen):
    try:
        next(gen)
    except StopIteration:
        pass


def main():
    patterns = sys.argv[1:]
    os.environ.setdefault("LLM_API_KEY", "test-key")
    os.environ.setdefault("LLM_BASE_URL", "http://127.0.0.1:8080/v1")

    conftest_fixtures = {}
    cpath = TESTS_DIR / "conftest.py"
    if cpath.exists():
        conftest_fixtures = collect_fixtures(load_module(cpath, "tests.conftest"))

    files = sorted(TESTS_DIR.glob("test_*.py"))
    if patterns:
        files = [f for f in files if any(p in f.name for p in patterns)]

    r = Runner()
    for f in files:
        r.run_file(f, conftest_fixtures)
        print("  %-52s pass=%-4d fail=%-3d skip=%-3d" % (
            f.name, r.passed, r.failed, r.skipped))

    print("\n" + "=" * 64)
    print("TOTAL  pass=%d  fail=%d  skip=%d" % (r.passed, r.failed, r.skipped))
    if r.failures:
        print("=" * 64)
        for fname, tname, tb in r.failures[:25]:
            print("\n--- FAIL %s::%s" % (fname, tname))
            print("\n".join(tb.strip().splitlines()[-6:]))
    return 1 if r.failed else 0


if __name__ == "__main__":
    sys.exit(main())
