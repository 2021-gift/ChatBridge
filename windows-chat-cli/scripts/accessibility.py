"""The small IAccessible2 subset used by the desktop adapters."""
import ctypes as ct
from ctypes import wintypes as wt
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent / "uia-deps"))
import comtypes.client as cc
from comtypes import BSTR, COMMETHOD, GUID, HRESULT, IUnknown

acc = cc.GetModule("oleacc.dll")
u = ct.windll.user32
u.SetProcessDPIAware()
u.GetForegroundWindow.restype = u.GetWindow.restype = wt.HWND


class Service(IUnknown):
    _iid_ = GUID("{6D5140C1-7436-11CE-8034-00AA006009FA}")
    _methods_ = [COMMETHOD([], HRESULT, "QueryService",
                           (["in"], ct.POINTER(GUID), "sid"),
                           (["in"], ct.POINTER(GUID), "iid"),
                           (["out"], ct.POINTER(ct.c_void_p), "res"))]


class IA2(acc.IAccessible):
    _iid_ = GUID("{E89F726E-C4F4-4C19-BB19-B647D7FA8478}")
    # Indexed from the first extension after IAccessible. Never call unused slots.
    _methods_ = ([COMMETHOD([], HRESULT, "unused" + str(i)) for i in range(4)]
                 + [COMMETHOD([], HRESULT, "scrollTo", (["in"], ct.c_int, "edge"))]
                 + [COMMETHOD([], HRESULT, "unused" + str(i)) for i in range(5, 13)]
                 + [COMMETHOD([], HRESULT, "get_uniqueID",
                              (["out"], ct.POINTER(ct.c_long), "uid"))]
                 + [COMMETHOD([], HRESULT, "unused" + str(i)) for i in range(14, 17)]
                 + [COMMETHOD([], HRESULT, "get_attributes", (["out"], ct.POINTER(BSTR), "attrs"))])


def ia2(node):
    ptr = node.QueryInterface(Service).QueryService(
        ct.byref(acc.IAccessible._iid_), ct.byref(IA2._iid_))
    if not ptr:
        raise ValueError("ia2_unavailable")
    return ct.cast(ptr, ct.POINTER(IA2))


def identity(node):
    value = ia2(node).get_uniqueID()
    if not value:
        raise ValueError("missing_id")
    return value


def attributes(node):
    """Only take the two simple properties needed by QQ. Never export their values."""
    raw = ia2(node).get_attributes() or ""
    result = {}
    for pair in raw.split(";"):
        key, sep, value = pair.partition(":")
        if sep and key in ("class", "id"):
            if key in result or "\\" in value:
                raise ValueError("ambiguous_attribute")
            result[key] = value
    return result


def scroll(node, bottom=False):
    ia2(node).scrollTo(3 if bottom else 2)
    time.sleep(1)


def obj(hwnd):
    result = ct.POINTER(acc.IAccessible)()
    ct.oledll.oleacc.AccessibleObjectFromWindow(
        wt.HWND(hwnd), wt.DWORD(-4), ct.byref(acc.IAccessible._iid_), ct.byref(result))
    if not result:
        raise ValueError("root_unavailable")
    return result


def at(node, path):
    for index in path:
        node = node.accChild(index).QueryInterface(acc.IAccessible)
    return node


def text_elements(root, budget, *, omit=None):
    """Yield text controls without requesting their names. Bound even unstable trees."""
    stack = [(root, 0, None)]
    while stack:
        node, depth, parent = stack.pop()
        budget[0] -= 1
        if budget[0] < 0 or depth > 36:
            raise ValueError("tree_limit")
        if omit and omit(node, parent, depth):
            continue
        if node.accRole(0) == 41:
            yield node
        count = node.accChildCount
        if count < 0 or count > min(1000, budget[0]):
            raise ValueError("tree_limit")
        for index in range(count, 0, -1):
            stack.append((at(node, (index,)), depth + 1, node))


def text_nodes(root, budget, *, omit=None):
    for node in text_elements(root, budget, omit=omit):
        text = node.accName(0)
        if text and text.strip():
            yield node, text
