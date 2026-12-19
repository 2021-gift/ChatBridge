"""QQ transaction logic. The desktop adapter never needs to know CLI flags."""
import time
import unicodedata


class Refused(Exception):
    """Stable identifiers. Do not copy untrusted UI strings into error descriptions."""


def preview_matches_row(labels, row, *, card_time=None, row_time=None, author=None):
    """Compare whole preview and row fields, never a keyword hit or a quoted line."""
    def clean(value):
        # QQ renders a newline or a nonbreaking space as a normal sidebar space.
        return " ".join(unicodedata.normalize("NFC", value).split())

    if not labels or not row:
        return False
    labels, parts = [clean(x) for x in labels], [clean(x) for x in row]
    sender = None
    if len(labels) >= 2 and labels[0].endswith((":", "：")):
        sender = labels.pop(0)[:-1].strip()
        if (not sender or sender not in parts[:-1]
                or (author is not None and clean(author) != sender)):
            return False
    elif len(labels) != 1:
        return False
    snippet = "".join(labels)
    if (not snippet or snippet.endswith(("...", "…", "⋯"))
            or (snippet.startswith("[") and snippet.endswith("]"))):
        return False
    if parts[-len(labels):] != labels:
        return False
    # A name and minute cannot distinguish the same short acknowledgement sent
    # to two chats. Do not treat punctuation, repeats or a timer as proof.
    meaningful = [c for c in snippet if c.isalnum()]
    if len(meaningful) < 4 or len(set(meaningful)) < 2:
        return False
    if row_time and card_time:
        a, b = ("".join(clean(t).split()) for t in (card_time, row_time))
        if a != b:
            return False
    return True


def merge_older(older, known):
    """Accept an unambiguous multi-block suffix/prefix, never a repeated single label."""
    if older == known:
        return [], "no_new_text"
    hits = [n for n in range(2, min(len(older), len(known)) + 1)
            if older[-n:] == known[:n]]
    if not hits:
        raise Refused("no_overlap")
    if len(hits) > 1 or len({tuple(b) for b in older[-hits[0]:]}) < 2:
        raise Refused("ambiguous_overlap")
    extra = older[:-hits[0]]
    return extra, None if extra else "no_new_text"


def merge_rows(older, older_ids, known, known_ids):
    """A stable row ID disambiguates identical acknowledgements in adjacent views."""
    a, b = tuple(older_ids), tuple(known_ids)
    if (len(a) != len(older) or len(b) != len(known) or not a or not b
            or len(set(a)) != len(a) or len(set(b)) != len(b)):
        raise Refused("pane_unconfirmed")
    common = set(a).intersection(b)
    if not common:
        raise Refused("no_overlap")
    n = len(common)
    if a[-n:] != b[:n] or older[-n:] != known[:n]:
        raise Refused("ambiguous_overlap")
    return older[:-n], a[:-n], None if n != len(a) else "no_new_text"


def unique(items, name):
    hits = [i for i, t in items.items() if t == name]
    if len(hits) != 1:
        raise Refused("ambiguous_title" if hits else "title_not_visible")
    return hits[0]


class Session:
    def __init__(self, view, sleep=time.sleep):
        self.v = view
        self.sleep = sleep
        self.before = view.state()
        self.initial_focus = view.focus()
        self.clicked = self.attempted = False
        self.current = None
        self.scrolls = 0
        self.checks = 0
        self.changed = False
        self.confirmed_pane = None
        self.recheck = False
        self.capture_count = 0
        self.last_ids = ()
        self.previous_ids = frozenset()
        self.previous_controls = frozenset()
        self.controls = ()

    def guard(self):
        if self.before == "unavailable" or self.v.state() != self.before:
            raise Refused("window_changed")
        self.changed |= self.v.focus() != self.initial_focus

    def sample(self, *, refresh=False):
        self.guard()
        if refresh:
            self.v.refresh()
        self.current = self.v.title()
        self.checks += 1
        self.guard()
        return self.current

    def stable_title(self, expected=None, *, optional=False):
        previous = None
        for index, wait in enumerate((0, .18, .45, .85)):
            if wait:
                self.sleep(wait)
            title = self.sample(refresh=index >= 2)
            if title and title == previous:
                if expected and title != expected:
                    raise Refused("title_mismatch")
                return title
            if expected and title and title != expected:
                raise Refused("title_mismatch")
            previous = title
        self.current = None
        if not optional:
            raise Refused("title_unavailable")

    def confirm_sidebar(self, target):
        items = self.v.items()
        unique(items, target)
        if not self.v.selected(target):
            raise Refused("selection_unconfirmed")

    def snapshot(self, target):
        """Guard both edges of each capture. Stronger settling for targeted reads."""
        self.confirm_sidebar(target)
        # A previous command or a person may have just switched the conversation.
        # Subsequent history pages are linked to this first snapshot by row IDs.
        verify_preview = self.capture_count == 0
        data, anchor = self.capture(target)
        if self.recheck:
            # A renderer can replace the title and rows before their text catches up.
            # Do not expose either sample if the two observations disagree.
            controls = self.controls
            self.sleep(1.25 if self.clicked else 2.05)
            self.sample(refresh=True)
            again, new_anchor = self.capture(target)
            if new_anchor != anchor or data != again or self.controls != controls:
                raise Refused("pane_changed")
            self.recheck = False
        self.confirm_sidebar(target)
        if verify_preview and (self.last_ids[-1] != anchor[1][-1]
                               or not self.v.preview_matches(target, data)):
            raise Refused("content_unconfirmed")
        if verify_preview:
            self.confirm_sidebar(target)
        if self.sample() != target or self.v.anchor() != anchor:
            raise Refused("chat_changed")
        return data

    def capture(self, target):
        if self.sample() != target:
            raise Refused("title_mismatch" if self.current else "title_unavailable")
        anchor = self.v.anchor()
        if not anchor or (self.confirmed_pane and anchor != self.confirmed_pane):
            raise Refused("pane_unconfirmed")
        if self.previous_ids.intersection(anchor[1]):
            raise Refused("content_unconfirmed")
        self.confirmed_pane = None
        self.capture_count += 1
        data = self.v.blocks()
        self.last_ids = tuple(self.v.captured_ids)
        self.controls = self.v.rendered_controls
        if data and (not self.controls or len(self.controls) != len(set(self.controls))
                     or self.previous_controls.intersection(self.controls)):
            raise Refused("content_unconfirmed")
        selected = set(self.last_ids)
        if (len(self.last_ids) != len(data) or len(selected) != len(data)
                or tuple(i for i in anchor[1] if i in selected) != self.last_ids
                or self.v.anchor() != anchor):
            raise Refused("pane_changed")
        if self.sample() != target:
            raise Refused("chat_changed" if self.current else "title_unavailable")
        if not data:
            raise Refused("no_text")
        return data, anchor

    def open(self, name, items):
        """One targeted action. Sparse post-click observation, no pre-click refresh."""
        idx = unique(items, name)
        old = self.sample()
        if old == name:
            self.stable_title(name)
            return
        if self.before == "hidden":
            raise Refused("hidden_switch_unsupported")
        if not old and not self.v.empty():
            raise Refused("title_unavailable")
        # Never collect the previous group's text just to confirm a switch.
        old_pane = self.v.anchor() if old else None
        if old and not old_pane:
            raise Refused("pane_unconfirmed")
        if old_pane:
            self.previous_ids = frozenset(old_pane[1])
            if self.recheck:
                self.previous_controls = frozenset(self.v.rendered_ids())
                if not self.previous_controls or self.v.anchor() != old_pane:
                    raise Refused("pane_changed")
        if self.sample() != old or unique(self.v.items(), name) != idx:
            raise Refused("sidebar_moved")
        action = self.v.action(idx, name)
        self.guard()
        self.attempted = True
        self.current = None
        action()
        self.clicked = True
        # WorkBuddy found that repeated root acquisition during an action could
        # prevent the renderer from settling. Only reacquire after a quiet period.
        for delay in (2, 1.4, 2, 1.2):
            self.sleep(delay)
            title = self.sample(refresh=True)
            if title and title not in (old, name):
                raise Refused("chat_changed")
            if title != name:
                continue
            anchor = self.v.anchor()
            # A new row at either edge can also be an incoming message in the old chat.
            if (not anchor or not self.v.selected(name) or self.previous_ids.intersection(anchor[1])
                    or (old_pane and anchor[0] == old_pane[0])):
                continue
            self.sleep(1.15)
            if self.sample() != name:
                raise Refused("switch_unconfirmed")
            if anchor == self.v.anchor():
                unique(self.v.items(), name)
                self.guard()
                self.confirmed_pane = anchor
                return
        raise Refused("switch_unconfirmed")

    def minimize(self):
        self.guard()
        if self.before == "foreground":
            raise Refused("foreground_qq")
        if self.before != "minimized":
            self.v.minimize()
            for _ in range(20):
                state = self.v.state()
                if state in ("minimized", "foreground", "unavailable"):
                    break
                self.sleep(.10)
        if self.v.state() != "minimized":
            raise Refused("minimize_unconfirmed")
        return dict(verified=True)

    def history(self, title, pages):
        data = self.snapshot(title)
        initial, keys = len(data), self.last_ids
        added, stop = [], "page_limit"
        for _ in range(pages):
            self.confirm_sidebar(title)
            self.stable_title(title)
            self.guard()
            self.scrolls += 1
            self.v.scroll(False)
            self.v.refresh()
            self.stable_title(title)
            older = self.snapshot(title)
            extra, prefix, reason = merge_rows(older, self.last_ids, data, keys)
            keys = prefix + keys
            added.append(len(extra))
            if reason:
                stop = reason
                break
            data = extra + data
        return dict(title=title, blocks=data, initial_count=initial, added=added,
                    pages_read=1 + len(added), stop=stop, position_restored=None)

    def latest(self, title):
        for i in range(16):
            self.confirm_sidebar(title)
            self.stable_title(title)
            if self.v.at_bottom():
                self.sleep(.25)
                if self.sample() == title and self.v.at_bottom():
                    return dict(title=title, bottom=True, verified=True)
                raise Refused("bottom_unconfirmed")
            if i == 15:
                break
            self.guard()
            self.scrolls += 1
            self.v.scroll(True)
            self.v.refresh()
        raise Refused("bottom_unconfirmed")

    def operate(self, op, name=None, pages=1, expected=None):
        self.guard()
        if op not in ("check", "list", "switch", "read", "history", "latest", "minimize"):
            raise Refused("invalid_action")
        if op == "minimize":
            return self.minimize()
        if op in ("history", "latest") and self.before != "foreground":
            # Never click another conversation as a side effect of a rejected history request.
            raise Refused("foreground_required")
        items = self.v.items()
        if not items:
            raise Refused("sidebar_unavailable")
        if op == "list":
            current = self.stable_title(optional=True)
            if current and (list(items.values()).count(current) != 1 or not self.v.selected(current)):
                current = None
            return dict(current=current, current_verified=bool(current), items=items)
        if expected and name:
            raise Refused("invalid_target")
        self.recheck = op in ("check", "read", "history")
        if name:
            self.open(name, items)
        elif op == "switch":
            raise Refused("target_required")
        title = self.stable_title(name or expected)
        self.confirm_sidebar(title)
        if op == "switch":
            if self.confirmed_pane and self.v.anchor() != self.confirmed_pane:
                raise Refused("pane_changed")
            if self.sample() != title or not self.v.anchor() or not self.v.selected(title):
                raise Refused("switch_unconfirmed")
            return dict(verified=True, title=title, switched=self.clicked, body_checked=False)
        if op == "latest":
            return self.latest(title)
        if op == "history":
            return self.history(title, pages)
        data = self.snapshot(title)
        if op == "check":
            return dict(conversations=len(items), blocks=len(data), minimized=self.before == "minimized")
        return dict(title=title, blocks=data, added=[], stop=None)

    def run(self, *args, **kwargs):
        op = args[0]
        try:
            result = self.operate(*args, **kwargs)
            after = self.v.state()
            if after != ("minimized" if op == "minimize" else self.before):
                raise Refused("window_changed")
            result["ok"] = True
        except Exception as exc:
            code = str(exc) if isinstance(exc, Refused) else "accessibility_unavailable"
            if self.attempted and not self.clicked and code == "accessibility_unavailable":
                code = "click_unconfirmed"
            result = dict(ok=False, code=code, error=code)
            try:
                after = self.v.state()
            except Exception:
                after = "unavailable"
            if self.attempted:
                result["next_action"] = "check_current_before_retry"
        try:
            changed = self.changed or self.v.focus() != self.initial_focus
        except Exception:
            changed = None
        return dict(source="qq_msaa", window_before=self.before, window_after=after,
                    foreground_changed=changed,
                    temporarily_restored=False, click_attempted=self.attempted, clicked=self.clicked,
                    title_checks=self.checks, captures=self.capture_count, scrolls=self.scrolls, **result)
