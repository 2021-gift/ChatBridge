"""QQ transaction logic. The desktop adapter never needs to know CLI flags."""
import re
import time
from datetime import datetime, timedelta
import unicodedata


class Refused(Exception):
    """Stable identifiers. Do not copy untrusted UI strings into error descriptions."""


def stale_sidebar_time(stamps, now):
    """After midnight a bare time later than now signals an unrefreshed sidebar."""
    clock = now.strftime("%H:%M")
    return any(re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", x)
               and x > clock for x in stamps)


def _preview_clean(value):
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFC", value).split())


def _preview_sender(preview):
    if len(preview) < 2 or not isinstance(preview[0], str):
        return None
    value = preview[0]
    if not value.endswith((":", "：")):
        return None
    return value[:-1] if value[:-1].strip() else None


def _preview_text_ok(text, minimum=4, distinct=2):
    if (not text or text.endswith(("...", "…", "⋯"))
            or (text.startswith("[") and text.endswith("]"))):
        return False
    chars = [c for c in text if c.isalnum()]
    return len(chars) >= minimum and len(set(chars)) >= distinct


def _preview_parse_time(value, now):
    """Return (kind, date-or-weekday, minute), or None."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    match = re.fullmatch(
        r"(?:(今天|昨天|前天|星期[一二三四五六日天]|"
        r"(?:[0-9]{4}/)?[0-9]{1,2}/[0-9]{1,2}))?"
        r"\s*((?:[01][0-9]|2[0-3]):[0-5][0-9])?",
        value,
    )
    if not match:
        return None
    day, minute = match.groups()
    today = now.date()
    if not day:
        return ("clock", today, minute) if minute else None
    offsets = {"今天": 0, "昨天": 1, "前天": 2}
    if day in offsets:
        return ("relative", today - timedelta(days=offsets[day]), minute)
    if day.startswith("星期"):
        weekday = "一二三四五六日".index(day[-1].replace("天", "日"))
        return ("weekday", weekday, minute)
    try:
        fields = [int(x) for x in day.split("/")]
        if len(fields) == 2:
            date = datetime(today.year, *fields).date()
            kind = "month_day"
        else:
            date = datetime(*fields).date()
            kind = "absolute"
    except (ValueError, OverflowError):
        return None
    if date > today:
        return None
    return kind, date, minute


def _preview_time_matches(card, stamp, stale, now):
    left = _preview_parse_time(card, now)
    right = _preview_parse_time(stamp, now)
    if left is None or right is None:
        return False
    lk, ld, lm = left
    rk, rd, rm = right

    # A message timestamp must contain a real minute.
    if rm is None or (lm is not None and lm != rm):
        return False

    # Preserve the two known midnight rollover cases.
    if stale and lm is not None and lm == rm:
        yesterday = now.date() - timedelta(days=1)
        two_days_ago = now.date() - timedelta(days=2)
        if (lk == "clock" and rk == "relative"
                and rd == yesterday):
            return True
        if (lk == "relative" and ld == yesterday
                and rk == "weekday" and rd == two_days_ago.weekday()):
            return True

    # A weekday alone cannot establish the date of an arbitrary old message.
    if lk == "weekday" or rk == "weekday":
        return lk == rk == "weekday" and ld == rd

    # A bare clock denotes today. Never silently discard a different date.
    if ld != rd:
        return False
    if ld == now.date() and rm > now.strftime("%H:%M"):
        return False
    return True


def _preview_content_mode(preview, content):
    """Classify exact full text, unique final node, or QQ's capped prefix."""
    if len(preview) < 2 or not content:
        return None
    if any(not _preview_clean(x) for x in [*preview[1:], *content]):
        return None
    snippet = _preview_clean("".join(preview[1:]))
    body = _preview_clean("".join(content))
    if not _preview_text_ok(snippet):
        return None

    # Compare complete text independently of accessibility-node boundaries.
    if snippet == body:
        return "full"

    # A final-node summary must be an entire, unique text node.
    # Reject repetitions, arbitrary suffixes and middle-node matches.
    if len(preview) == 2 and len(content) >= 2:
        tail = _preview_clean(content[-1])
        if (snippet == tail and _preview_text_ok(snippet, 8, 6)
                and body.endswith(tail)
                and body.find(tail) == len(body) - len(tail)):
            return "tail"

    # Preserve the existing 120 non-space character exception.
    if (len("".join(snippet.split())) == 120
            and len(body) > len(snippet)
            and body.startswith(snippet)):
        return "capped"
    return None


def extended_preview(preview, content, author, card, stamp, stale, now):
    """Validate structured sender, timestamp and latest-message content."""
    if not author or not card or not stamp or not content:
        return False
    sender = _preview_sender(preview)
    if sender is None or _preview_clean(sender) != _preview_clean(author):
        return False
    if not _preview_time_matches(card, stamp, stale, now):
        return False
    mode = _preview_content_mode(preview, content)
    if mode is None:
        return False
    snippet = _preview_clean("".join(preview[1:]))
    parsed = _preview_parse_time(card, now)
    date_only = parsed[2] is None

    if mode == "full":
        # Whole-message equality is stronger than a truncated prefix.
        if date_only or stale:
            return _preview_text_ok(snippet, 8, 6)
        return _preview_text_ok(snippet)
    if mode == "tail":
        return _preview_text_ok(snippet, 8, 6)
    if mode == "capped":
        required = 24 if date_only else 8
        return _preview_text_ok(snippet, 4, required)
    return False


def preview_matches_row(labels, row, *, card_time=None, row_time=None, author=None):
    """Compare complete row fields. Never search arbitrary quoted fields."""
    if not labels or not row:
        return False
    labels = list(labels)
    parts = list(row)
    if any(not _preview_clean(x) for x in [*labels, *parts]):
        return False

    if len(labels) == 1:
        # Retain the original senderless single-field comparison.
        snippet = _preview_clean(labels[0])
        if not _preview_text_ok(snippet):
            return False
        if snippet != _preview_clean(parts[-1]):
            return False
        if card_time and row_time:
            a = "".join(_preview_clean(card_time).split())
            b = "".join(_preview_clean(row_time).split())
            if a != b:
                return False
        return True

    sender = _preview_sender(labels)
    if sender is None or len(parts) < 2:
        return False
    if _preview_clean(parts[0]) != _preview_clean(sender):
        return False
    if author is not None and _preview_clean(author) != _preview_clean(sender):
        return False

    content = parts[1:]
    mode = _preview_content_mode(labels, content)
    if mode is None:
        return False

    if card_time and row_time:
        return extended_preview(
            labels, content, parts[0], card_time, row_time,
            False, datetime.now(),
        )

    # Without a timestamp, retain only the original exact node layout.
    # No new merged, tail or truncated fallback is permitted here.
    if mode != "full" or len(labels) - 1 != len(content):
        return False
    return ([_preview_clean(x) for x in labels[1:]]
            == [_preview_clean(x) for x in content])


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

    def snapshot(self, target, *, retry_preview=False, initial=False):
        """Guard both edges of each capture. Stronger settling for targeted reads."""
        self.confirm_sidebar(target)
        # A previous command or a person may have just switched the conversation.
        # Subsequent history pages are linked to this first snapshot by row IDs.
        verify_preview = initial or self.capture_count == 0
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
        if verify_preview and self.last_ids[-1] != anchor[1][-1]:
            raise Refused("content_unconfirmed")
        if verify_preview and not self.v.preview_matches(target, data):
            if not retry_preview:
                raise Refused("content_unconfirmed")
            # Retry only a lagging preview, never a failed identity check or click.
            self.sleep(3)
            if self.sample(refresh=True) != target:
                raise Refused("chat_changed")
            self.recheck = True
            return self.snapshot(target, initial=True)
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

    def open(self, name, items, *, recover=False):
        """Only an explicit switch can reselect after a verified empty QQ panel."""
        idx = unique(items, name)
        old = self.sample()
        if old == name:
            self.stable_title(name)
            return
        if self.before == "hidden":
            raise Refused("hidden_switch_unsupported")
        origin = None
        eligible = recover and self.before in ("minimized", "background")

        def placeholder():
            return (eligible and self.v.empty_aio() and self.v.selected_name() is None
                    and self.v.anchor() is None and self.v.items() == items)

        blank = not old and placeholder()
        pending = self.v.action(idx, name) if blank else None
        if not old and (blank or not self.v.empty()):
            if not recover:
                raise Refused("title_unavailable")
            self.sleep(2)
            old = self.sample(refresh=True)
            if old == name:
                self.stable_title(name)
                return
            if not old:
                origin = self.v.selected_name()
                if origin:
                    unique(self.v.items(), origin)
                elif not (blank and placeholder()):
                    raise Refused("title_unavailable")
        # Never collect the previous group's text just to confirm a switch.
        old_pane = self.v.anchor() if old or origin else None
        if origin:
            self.sleep(.6)
            if (self.sample() or self.v.selected_name() != origin
                    or self.v.anchor() != old_pane):
                raise Refused("sidebar_moved")
            unique(self.v.items(), origin)
        if (old or origin) and not old_pane and origin != name:
            raise Refused("pane_unconfirmed")
        if origin == name:
            # Reselecting the same row may legitimately keep the pane. Switch
            # returns no body and still requires a restored, stable header.
            old_pane = None
        if old_pane:
            self.previous_ids = frozenset(old_pane[1])
            if self.recheck:
                self.previous_controls = frozenset(self.v.rendered_ids())
                if not self.previous_controls or self.v.anchor() != old_pane:
                    raise Refused("pane_changed")
        if self.sample() != old or unique(self.v.items(), name) != idx:
            raise Refused("sidebar_moved")
        if origin and (self.v.selected_name() != origin or self.changed):
            raise Refused("sidebar_moved")
        action = pending or self.v.action(idx, name)
        self.guard()
        if self.changed:
            raise Refused("foreground_changed")
        if pending and (old or not placeholder()):
            raise Refused("sidebar_moved")
        self.attempted = True
        self.current = None
        action()
        self.clicked = True
        # WorkBuddy found that repeated root acquisition during an action could
        # prevent the renderer from settling. Only reacquire after a quiet period.
        delays = (2, 3, 4, 5) if self.before in ("minimized", "background") else (2, 2, 3, 3)
        # Require two consecutive positive observations, never just a missing title.
        retry_allowed = eligible and bool(old) and not pending
        seen_blank = False
        for step, delay in enumerate(delays):
            self.sleep(delay)
            title = self.sample(refresh=True)
            if title and title not in (old, origin, name):
                raise Refused("chat_changed")
            if retry_allowed:
                empty = not title and placeholder()
                if empty and seen_blank and step < len(delays) - 1:
                    self.guard()
                    if self.changed or self.sample() or not placeholder():
                        raise Refused("sidebar_moved")
                    # Reuse the original closure: it verifies row ID, index and name.
                    action()
                    retry_allowed = False
                elif title == name or self.changed or (seen_blank and not empty):
                    retry_allowed = False
                seen_blank = empty
            if title != name:
                continue
            anchor = self.v.anchor()
            # A new row at either edge can also be an incoming message in the old chat.
            if (not anchor or not self.v.selected(name) or self.previous_ids.intersection(anchor[1])
                    or (old_pane and anchor[0] == old_pane[0])):
                continue
            self.sleep(1.15)
            second = self.sample()
            if second and second not in (old, origin, name):
                raise Refused("chat_changed")
            if second != name or not self.v.selected(name):
                continue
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
        return dict(title=title, blocks=data, row_ids=list(keys), initial_count=initial, added=added,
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
            self.open(name, items, recover=op == 'switch')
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
        data = self.snapshot(title, retry_preview=bool(expected) and
                             self.before in ("background", "minimized"))
        if op == "check":
            return dict(conversations=len(items), blocks=len(data), minimized=self.before == "minimized")
        return dict(title=title, blocks=data, row_ids=list(self.last_ids), added=[], stop=None)

    def run(self, *args, **kwargs):
        op = args[0]
        try:
            result = self.operate(*args, **kwargs)
            after = self.v.state()
            if after != ("minimized" if op == "minimize" else self.before):
                raise Refused("window_changed")
            result["ok"] = True
            if op in ("check", "read", "history"):
                mode = getattr(self.v, "_qq042_preview_diagnostic", None)
                if mode:
                    result["preview_verification"] = mode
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


qq042_normalize = _preview_clean


def qq042_split_preview(preview):
    if not isinstance(preview, (list, tuple)):
        return None
    if not 2 <= len(preview) <= 32:
        return None

    values = [qq042_normalize(x) for x in preview]
    if not all(values):
        return None
    if not values[0].endswith((":", "：")):
        return None

    sender = values[0][:-1].strip()
    if not sender or len(sender) > 128:
        return None
    return sender, values[1:]


def qq042_time_matches(card_time, row_time, now=None):
    """Match typed date fields, including new localized month/day labels."""
    now = now or datetime.now()
    a, b = map(_preview_clean, (card_time, row_time))
    if _preview_time_matches(a, b, False, now):
        return True
    card = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})", a)
    row = re.fullmatch(
        r"(?:(\d{4})[年/.-])?(\d{1,2})[月/.-](\d{1,2})日?"
        r"(?:\s+(上午|下午)?\s*([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?)?", b)
    if not card or not row:
        return False
    year, month, day, half, hour, minute = row.groups()
    if tuple(map(int, card.groups())) != (int(month), int(day)):
        return False
    if half and not 1 <= int(hour) <= 12:
        return False
    h = int(hour or 0)
    if half:
        h = h % 12 + (12 if half == "下午" else 0)
    try:
        stamp = datetime(int(year or now.year), int(month), int(day), h, int(minute or 0))
    except ValueError:
        return False
    return stamp.year == now.year and stamp <= now


def qq042_multiline_matches(snippets, body):
    if not snippets or not body:
        return False
    if len(snippets) > 32 or len(body) > 128:
        return False

    left = [qq042_normalize(x) for x in snippets]
    right = [qq042_normalize(x) for x in body]
    if not all(left) or not all(right):
        return False

    value = "".join(left)
    if (len(value) > 4096
            or value.endswith(("...", "…", "⋯"))
            or re.fullmatch(r"\[[^\[\]]{1,24}\]", value)):
        return False

    meaningful = [x for x in value if x.isalnum()]
    if len(meaningful) < 4 or len(set(meaningful)) < 2:
        return False

    # R2：完整节点匹配。
    if left == right:
        return True

    # R2：完整正文，仅节点拆分不同。
    left_forms = {"".join(left), " ".join(left)}
    right_forms = {"".join(right), " ".join(right)}
    if left_forms.intersection(right_forms):
        return True

    # R3：精确节点后缀，禁止任意字符串子串。
    k = len(left)
    if not 2 <= k < len(right):
        return False
    if right[-k:] != left:
        return False

    # 同一正文内重复出现该节点序列也拒绝。
    hits = sum(
        right[i:i + k] == left
        for i in range(len(right) - k + 1)
    )
    return hits == 1


class PreviewEvidence:
    """WorkBuddy's QQ card, quote and system-tip checks. Contains no COM dependencies."""

    @staticmethod
    def _qq042_unique_suffix(e):
        snippets = tuple(
            qq042_normalize(x) for x in e["snippets"]
        )
        k = len(snippets)
        if not k or not all(snippets):
            return False

        # 其他已加载消息中出现相同连续节点即拒绝。
        for block in e["all_blocks"][:-1]:
            values = tuple(qq042_normalize(x) for x in block)
            for i in range(len(values) - k + 1):
                if values[i:i + k] == snippets:
                    return False
        return True

    @staticmethod
    def _qq042_card_fallback(e):
        if not e["wrapper_ok"]:
            return False
        if not e["last_labels"] or not e["controls"]:
            return False

        sender = e["sender"]
        if not sender or sender not in e["authors"]:
            return False
        if e["avatar"] and e["avatar"] != sender:
            return False

        values = [_preview_clean(x) for x in e["snippets"]]
        # Multiple identical [image] placeholders are common in QQ NT. Require one
        # actual picture element per placeholder, in the latest row's body only.
        if e.get("image_count"):
            return (len(values) == e["image_count"] == e["element_count"]
                    and 1 <= len(values) <= 31 and set(values) == {"[图片]"}
                    and not e["content"] and not e["body"] and e["avatar"] == sender
                    and e["row_time"] is not None
                    and qq042_time_matches(e["card_time"], e["row_time"])
                    and all(not n or _preview_clean(n) == "[图片]" for n in e["semantic_names"]))
        if len(values) != 1 or values[0] not in {
                "[链接]", "[分享]", "[卡片]", "[图片]", "[文件]", "[视频]",
                "[语音]", "[表情]", "[动画表情]", "【链接】", "【分享】", "【卡片】"}:
            return False
        value = values[0]
        if any(_preview_clean(x) != value for x in (*e["body"], *e["content"])):
            return False
        card = _preview_clean(e["card_time"])
        if not _preview_parse_time(card, datetime.now()):
            return False

        # 时间戳缺失允许降级，明确冲突仍然拒绝。
        if e["row_time"] is not None:
            if not qq042_time_matches(card, e["row_time"]):
                return False

        # 可访问名称为空允许降级，明确类型冲突拒绝。
        names = {qq042_normalize(x)
                 for x in e["semantic_names"]}
        names.discard("")
        if names and names != {value}:
            return False

        mix = set(e["mix_classes"])
        inner = set(e["body_classes"])
        shape = (
            e["mix_shape"]
            or "mix-message__contain" in mix
            or "mix-message__inner" in inner
            or ("msg-content-container" in mix
                and "message-content" in inner)
        )
        if shape:
            return True

        # 有限降级：容器内部类名无法取得时，
        # 必须同时具备头像、用户名和精确占位类型。
        return (
            not mix and not inner
            and e["avatar"] == sender
            and value in {"[链接]", "[分享]", "[卡片]",
                          "[图片]", "[文件]", "[视频]"}
        )

    @staticmethod
    def _qq042_accept_evidence(evidence):
        if evidence is None:
            return False
        e = evidence

        if not e["anchor"] or not e["all_ids"]:
            return False
        if tuple(e["anchor"][1]) != e["all_ids"]:
            return False
        if e["all_ids"][-1] != e["last_id"]:
            return False
        if len(e["all_ids"]) != len(e["all_blocks"]):
            return False
        if len(set(e["all_ids"])) != len(e["all_ids"]):
            return False

        controls = e["all_controls"]
        if not controls or len(set(controls)) != len(controls):
            return False
        if not e["controls"]:
            return False
        if controls[-len(e["controls"]):] != e["controls"]:
            return False
        if e["last_labels"] != e["all_blocks"][-1]:
            return False

        if e.get("gray_tip"):
            # A genuine gray-tip row has no author. Never accept a contradictory time.
            return (not e["sender"] and not e["authors"] and not e["body"]
                    and not qq042_split_preview(e["snippets"])
                    and bool(_preview_parse_time(e["card_time"], datetime.now()))
                    and (e["row_time"] is None
                         or qq042_time_matches(e["card_time"], e["row_time"])))

        if not e["sender"] or tuple(e["authors"]) != (e["sender"],):
            return False
        if e["avatar"] and e["avatar"] != e["sender"]:
            return False

        if PreviewEvidence._qq042_card_fallback(e):
            return True

        # Ordinary text needs a matching timestamp and a distinct body.
        if not e["body"] or e["row_time"] is None:
            return False
        if not qq042_time_matches(e["card_time"], e["row_time"]):
            return False
        if not qq042_multiline_matches(e["snippets"], e["body"]):
            return False

        left = tuple(qq042_normalize(x) for x in e["snippets"])
        right = tuple(qq042_normalize(x) for x in e["body"])
        if left != right or e["content"] != e["body"]:
            if not PreviewEvidence._qq042_unique_suffix(e):
                return False
            joined = _preview_clean("".join(left))
            if any(joined in _preview_clean("".join(row)) for row in e["all_blocks"][:-1]):
                return False
        return True


def select_open_window(matches, expected):
    """Only disambiguate by a unique existing selection. Never use this for switching."""
    if len(matches) == 1:
        return matches[0]
    if expected and matches:
        try:
            hits = [v for v in matches if v.title() == expected and v.selected(expected)
                    and list(v.items().values()).count(expected) == 1]
            if len(hits) == 1:
                return hits[0]
        except Exception:
            pass
    raise Refused("multiple_qq_windows" if matches else "sidebar_unavailable")
