"""Feishu via UI Automation, with a guarded MSAA fallback for older layouts."""
import sys
import time

from accessibility import at, cc, identity, obj, scroll, text_elements, text_nodes, u
import feishu_uia as fs
from bridge_contract import desktop_main

SIDE = (1,) * 9 + (2, 2, 1, 2)
BODY = (1,) * 6 + (2,) + (1,) * 10
HEADER = BODY + (1, 1, 2, 1, 1)
CHAT = BODY + (2, 1, 1, 1, 1, 1, 1)


def entries(root):
    sidebar = at(root, SIDE)
    count = sidebar.accChildCount
    if not 0 <= count <= 500:
        raise fs.FeishuError("tree_limit")
    out = {}
    for i in range(1, count + 1):
        try:
            node = at(sidebar, (i, 1, 1, 1, 1, 2, 1, 1))
            if node.accRole(0) == 41 and (node.accName(0) or "").strip():
                out[i] = node.accName(0)
        except Exception:
            continue
    return out


class Legacy:
    def __init__(self, hwnd, pid):
        self.hwnd, self.pid = hwnd, pid
        self.before = fs.state(u, hwnd, pid)
        if self.before == "hidden":
            raise fs.FeishuError("sidebar_unavailable")
        self.refresh()

    def guard(self):
        if fs.state(u, self.hwnd, self.pid) != self.before:
            raise fs.FeishuError("window_state_changed")

    def refresh(self):
        self.guard()
        self.root = obj(self.hwnd)
        self.items = entries(self.root)
        self.guard()

    def title(self):
        try:
            name = at(self.root, HEADER).accName(0)
            return name if name in self.items.values() else None
        except Exception:
            return None

    @staticmethod
    def control_ids(nodes):
        return tuple(identity(node) for node in nodes)

    def open_target(self, name):
        idx = fs.unique(self.items, name)
        old = self.title()
        if old == name:
            return False
        if self.before != "background" and self.before != "foreground":
            raise fs.FeishuError("open_target_in_feishu_first")
        path = SIDE + (idx, 1, 1, 1, 1)
        row_id = identity(at(self.root, path))
        old_pane = at(self.root, CHAT)
        pane = identity(old_pane)
        self.previous_controls = frozenset(self.control_ids(text_elements(old_pane, [12000])))
        self.refresh()
        row = at(self.root, path)
        if (self.title() != old or identity(at(self.root, CHAT)) != pane
                or fs.unique(self.items, name) != idx or identity(row) != row_id
                or row.accDefaultAction(0) not in ("点击", "单击", "click", "Click")):
            raise fs.FeishuError("sidebar_moved")
        self.guard()
        self.click_attempted = True
        row.accDoDefaultAction(0)
        self.clicked = True
        time.sleep(2)
        self.refresh()
        if self.title() != name or identity(at(self.root, CHAT)) == pane:
            raise fs.FeishuError("switch_unconfirmed")
        return True

    def page(self, title):
        if self.title() != title:
            raise fs.FeishuError("chat_changed")
        pane = at(self.root, CHAT)
        anchor = identity(pane)
        rows = list(text_nodes(pane, [12000]))
        if not rows:
            raise fs.FeishuError("no_visible_text")
        self.refresh()
        if self.title() != title or identity(at(self.root, CHAT)) != anchor:
            raise fs.FeishuError("chat_changed")
        return [r[0] for r in rows], [r[1] for r in rows]

    def scroll(self, node, latest):
        self.guard()
        scroll(node, latest)


def legacy(args):
    candidates = []
    for hwnd, pid in fs.windows(u):
        try:
            view = Legacy(hwnd, pid)
        except Exception:
            continue
        if view.items:
            candidates.append(view)
    if len(candidates) != 1:
        raise fs.FeishuError("multiple_feishu_windows" if candidates else "sidebar_unavailable")
    return fs.transaction(candidates[0], args, u, "feishu_msaa")


def run(args):
    try:
        module = cc.GetModule("UIAutomationCore.dll")
        api = cc.CreateObject(module.CUIAutomation8, interface=module.IUIAutomation)
        result = fs.run(api, module, u, args)
        if result is None:
            result = legacy(args)
        return {"ok": True, **result}
    except fs.FeishuError as exc:
        return dict(ok=False, error=str(exc))
    except ValueError as exc:
        return dict(ok=False, error="window_busy" if "Another ChatBridge" in str(exc)
                    else "accessibility_unavailable")
    except Exception:
        return dict(ok=False, error="accessibility_unavailable")


if __name__ == "__main__":
    sys.exit(desktop_main("feishu", run))
