"""最小 pytest 桩。本沙箱没有安装 pytest（ModuleNotFoundError），而仓库里也没有
规格书提到的自建运行器。这个桩只实现测试套件实际用到的那部分 API。
"""
from __future__ import annotations

import os
import re
import sys
from contextlib import contextmanager


class Skipped(Exception):
    pass


class Failed(Exception):
    pass


def skip(reason="", allow_module_level=False):
    raise Skipped(reason)


def fail(msg="", pytrace=True):
    raise Failed(msg)


def xfail(reason=""):
    raise Skipped("xfail: " + reason)


def importorskip(name, minversion=None, reason=None):
    try:
        __import__(name)
    except ImportError:
        raise Skipped(reason or ("missing module: " + name))
    return sys.modules[name]


@contextmanager
def raises(expected, match=None):
    holder = _ExcInfo()
    try:
        yield holder
    except expected as e:  # noqa: B902
        holder.value = e
        holder.type = type(e)
        if match is not None and not re.search(match, str(e)):
            raise AssertionError(
                "pattern %r not found in %r" % (match, str(e))
            )
        return
    except Exception as e:  # noqa: B902
        raise AssertionError(
            "expected %r but got %r: %s" % (expected, type(e), e)
        )
    raise AssertionError("DID NOT RAISE %r" % (expected,))


class _ExcInfo:
    def __init__(self):
        self.value = None
        self.type = None


class approx:
    def __init__(self, expected, rel=None, abs=None, nan_ok=False):
        self.expected = expected
        self.rel = rel
        self.abs = abs

    def _cmp_scalar(self, a, b):
        if self.abs is not None and self.rel is None:
            return abs(a - b) <= self.abs
        rel = 1e-6 if self.rel is None else self.rel
        tol = max(rel * max(abs(a), abs(b)), self.abs if self.abs else 1e-12)
        return abs(a - b) <= tol

    def __eq__(self, other):
        e = self.expected
        if isinstance(e, (list, tuple)):
            return len(e) == len(other) and all(
                self._cmp_scalar(x, y) for x, y in zip(other, e)
            )
        if isinstance(e, dict):
            return set(e) == set(other) and all(
                self._cmp_scalar(other[k], e[k]) for k in e
            )
        return self._cmp_scalar(other, e)

    def __repr__(self):
        return "approx(%r)" % (self.expected,)


def fixture(func=None, *, scope="function", autouse=False, params=None,
            name=None, ids=None):
    def wrap(f):
        f._is_fixture = True
        f._fixture_scope = scope
        f._fixture_autouse = autouse
        f._fixture_params = params
        f._fixture_name = name or f.__name__
        return f
    return wrap(func) if func is not None else wrap


class _MarkDecorator:
    def __init__(self, name):
        self.name = name
        self.args = ()
        self.kwargs = {}

    def __call__(self, *args, **kwargs):
        # \u4f5c\u4e3a\u88f8\u88c5\u9970\u5668\u7528\uff1a@pytest.mark.slow
        if len(args) == 1 and not kwargs and callable(args[0]):
            fn = args[0]
            marks = getattr(fn, "_pytest_marks", [])
            marks.append((self.name, (), {}))
            fn._pytest_marks = marks
            return fn

        def deco(fn):
            marks = getattr(fn, "_pytest_marks", [])
            marks.append((self.name, args, kwargs))
            fn._pytest_marks = marks
            return fn
        return deco


class _MarkNamespace:
    def __getattr__(self, item):
        return _MarkDecorator(item)


mark = _MarkNamespace()


class MonkeyPatch:
    def __init__(self):
        self._undo = []

    def setenv(self, name, value, prepend=None):
        self._undo.append(("env", name, os.environ.get(name)))
        os.environ[name] = str(value)

    def delenv(self, name, raising=True):
        self._undo.append(("env", name, os.environ.get(name)))
        os.environ.pop(name, None)

    def setattr(self, target, name, value=None, raising=True):
        if isinstance(target, str):
            mod, _, attr = target.rpartition(".")
            value = name
            target = __import__(mod, fromlist=[attr])
            name = attr
        old = getattr(target, name, _MISSING)
        self._undo.append(("attr", target, name, old))
        setattr(target, name, value)

    def delattr(self, target, name, raising=True):
        old = getattr(target, name, _MISSING)
        self._undo.append(("attr", target, name, old))
        if hasattr(target, name):
            delattr(target, name)

    def setitem(self, dic, name, value):
        self._undo.append(("item", dic, name, dic.get(name, _MISSING)))
        dic[name] = value

    def delitem(self, dic, name, raising=True):
        self._undo.append(("item", dic, name, dic.get(name, _MISSING)))
        dic.pop(name, None)

    def syspath_prepend(self, path):
        self._undo.append(("syspath", list(sys.path)))
        sys.path.insert(0, str(path))

    def chdir(self, path):
        self._undo.append(("cwd", os.getcwd()))
        os.chdir(str(path))

    def undo(self):
        for entry in reversed(self._undo):
            kind = entry[0]
            if kind == "env":
                _, name, old = entry
                if old is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = old
            elif kind == "attr":
                _, target, name, old = entry
                if old is _MISSING:
                    if hasattr(target, name):
                        delattr(target, name)
                else:
                    setattr(target, name, old)
            elif kind == "item":
                _, dic, name, old = entry
                if old is _MISSING:
                    dic.pop(name, None)
                else:
                    dic[name] = old
            elif kind == "syspath":
                sys.path[:] = entry[1]
            elif kind == "cwd":
                os.chdir(entry[1])
        self._undo = []


class _Missing:
    pass


_MISSING = _Missing()


class PytestUnraisableExceptionWarning(Warning):
    pass


__all__ = [
    "approx", "fail", "fixture", "importorskip", "mark", "MonkeyPatch",
    "raises", "skip", "xfail", "Skipped", "Failed",
]
