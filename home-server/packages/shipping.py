"""Shipping emails -> package notices -> the packages Hearth shows. Pure functions, no I/O.

One Gmail message (the API's `format=full` shape) becomes zero or more *notices*
(`notices_from_message`): a small dict holding only what the summary needs, with every
tracking and order number already hashed. Notices are what the state file caches, so a
message body is read once and the raw numbers never reach the disk.

`build_packages` groups notices about the same shipment (tracking number first, then order
number, then Gmail thread), lets the latest email decide the status, and drops what the wall
shouldn't show. When unsure whether an email is a shipping notice, it is left out: a wrong
package on the family wall is worse than a missing one.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import re
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from email.utils import getaddresses, parseaddr
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

#: Bump when the parser changes what it makes of an email: the cache is then read again.
PARSER_VERSION = 1

HOUSEHOLD_TZ = ZoneInfo("America/New_York")
CARRIERS = ("ups", "usps", "fedex", "amazon", "dhl", "ontrac", "lasership", "other")
STATUSES = ("ordered", "shipped", "out_for_delivery", "delivered", "delayed")

MAX_PACKAGES = 20
#: A delivered package stays on the wall this long after its delivery email.
DELIVERED_KEEP = dt.timedelta(hours=24)
#: An order that never got further than "ordered" is dropped after this long.
ORDERED_KEEP = dt.timedelta(days=10)
#: A package not known delivered is dropped this many days after its expected (last) day:
#: many stores never send a delivered email, and it would otherwise sit there for weeks.
EXPECTED_GRACE_DAYS = 2
#: An expected date further than this from the email's own date is a misreading.
EXPECTED_PAST_DAYS = 7
EXPECTED_FUTURE_DAYS = 60
#: How much of a body is searched for dates and numbers.
BODY_CHARS = 12000
STORE_CHARS = 40

# --- senders -------------------------------------------------------------------------------

#: Mail from these (and their subdomains) is the carrier itself.
CARRIER_DOMAINS = {
    "ups.com": "ups",
    "usps.com": "usps",
    "fedex.com": "fedex",
    "dhl.com": "dhl",
    "ontrac.com": "ontrac",
    "lasership.com": "lasership",
}
#: Personal mailboxes: a person writing about a package is not a shipping notice.
FREE_MAIL = {
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "hotmail.com", "outlook.com",
    "live.com", "msn.com", "icloud.com", "me.com", "mac.com", "aol.com", "proton.me",
    "protonmail.com", "comcast.net", "verizon.net", "att.net", "sbcglobal.net",
}  # fmt: skip
#: Deliveries that aren't parcels (food, rides, groceries) and payment services that
#: echo a store's own notices.
DENY_DOMAINS = {
    "doordash.com", "ubereats.com", "uber.com", "grubhub.com", "postmates.com", "seamless.com",
    "instacart.com", "gopuff.com", "lyft.com", "dominos.com", "pizzahut.com", "papajohns.com",
    "starbucks.com", "chipotle.com", "panerabread.com", "paypal.com", "venmo.com", "cash.app",
    "squareup.com", "shipt.com",
}  # fmt: skip
#: Shipping platforms that send for many stores: their domain is not the store's name.
PLATFORM_DOMAINS = {
    "narvar.com", "aftership.com", "shopify.com", "shopifyemail.com", "shop.app", "route.com",
    "shipstation.com", "shippingeasy.com", "wonderment.com", "malomo.com", "parcelpanel.com",
}  # fmt: skip
#: Local parts that mean "not a shipment" even from a store (digital orders).
DENY_LOCAL_PARTS = ("digital-no-reply",)
#: A display name that claims to be a carrier from somewhere else is a phishing tell.
CARRIER_BRAND = re.compile(r"\b(?:ups|usps|fedex|dhl|postal service|post office)\b", re.I)

#: Gmail labels that mean "not a notice for the wall".
DROP_LABELS = {"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_FORUMS", "SPAM", "TRASH", "SENT", "DRAFT", "CHAT"}
#: Headers checked against `exclude_addresses` (belt and braces beside the query).
ADDRESS_HEADERS = ("to", "cc", "delivered-to", "from", "reply-to", "x-original-to", "x-forwarded-to", "x-forwarded-for")

# --- status --------------------------------------------------------------------------------

#: Subjects that are never a package on its way to the house.
NEGATIVE_SUBJECT = re.compile(
    r"\b(?:returns?|returned|refund(?:ed)?|cancel(?:l?ed|lation)?|pick\s?up|pickup|review|rate|rating|"
    r"feedback|survey|how did we do|how was|tell us|recommend(?:ed|ations?)?|deals?|sale|coupon|promo|"
    r"rewards?|points|subscribe|newsletter|password|sign[- ]?in|verify|verification|security|"
    r"payment (?:due|failed|declined)|statement|invoice|bill|reservation|tickets?|flight|e-?gift|"
    r"wish ?list|back in stock|price drop|cart|"
    r"buy again|reorder|recall)\b|%\s*off|\bsave\s+\$?\d",
    re.I,
)
#: Ordered by priority: the first that matches decides.
SUBJECT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(
        r"\b(?:delay(?:ed)?|running late|(?:arrive|arriving|be) late|exception|attempted|delivery attempt|"
        r"unable to deliver|could\s?n[o']?t (?:be )?deliver(?:ed)?|missed (?:your )?delivery|rescheduled|"
        r"not (?:been )?delivered|undeliverable|on hold)\b", re.I), "delayed"),
    (re.compile(r"\b(?:will|to|should|can|may) be delivered\b|\bbeing delivered\b", re.I), "shipped"),
    (re.compile(r"\bout for delivery\b", re.I), "out_for_delivery"),
    (re.compile(r"\b(?:delivered|ha(?:s|ve) arrived|was left)\b|^\s*arrived\b", re.I), "delivered"),
    (re.compile(
        r"\b(?:shipped|on (?:its|the|their) way|(?:is|are) coming|arriving|arrives|in transit|"
        r"scheduled for delivery|expected delivery|estimated delivery|delivery (?:date|scheduled)|"
        r"shipment|shipping confirm(?:ation|ed)?|ship notification|tracking (?:number|info(?:rmation)?)|"
        r"label created|heading your way|headed your way|en route)\b", re.I), "shipped"),
)
#: Subjects that say "something changed" without saying what: the body decides.
UPDATE_SUBJECT = re.compile(
    r"\b(?:shipping|shipment|delivery|order|package|tracking) (?:status )?updates?\b|\bupdate on your (?:order|package|shipment|delivery)\b",
    re.I,
)
ORDERED_SUBJECT = re.compile(
    r"^\s*ordered\s*:|\border (?:confirmation|confirmed|received|placed)\b|\bthanks?(?: you)? for (?:your )?(?:order|purchase)\b|"
    r"\bwe(?:'ve| have)? received your order\b|\byour order has been (?:placed|received|confirmed)\b|"
    r"\bconfirmation of your order\b|\border #?\s?[a-z0-9-]+ (?:is |has been )?confirmed\b|\byour (?:etsy )?purchase from\b",
    re.I,
)
#: Body phrases, read only for carrier mail and "update" subjects. Strong forms only:
#: "when it's delivered" must not count as delivered.
BODY_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:has been|was|were|have been) delivered\b|\bdelivered (?:today|yesterday|on|at)\b", re.I), "delivered"),
    (re.compile(r"\b(?:is|are) out for delivery\b|\bout for delivery today\b", re.I), "out_for_delivery"),
    (re.compile(r"\b(?:is|are|has been|have been) delayed\b|\brunning late\b|\bdelivery exception\b|\bdelivery (?:was )?attempted\b", re.I), "delayed"),
    (re.compile(r"\b(?:has|have) shipped\b|\b(?:is|are) on (?:its|the|their) way\b|\bin transit\b|\bscheduled for delivery\b", re.I), "shipped"),
)
#: An order confirmation counts only when it is about something that will be shipped.
SHIPPING_INTENT = re.compile(
    r"\bship(?:ping)? (?:to|address)\b|\bshipping (?:method|speed)\b|\bdeliver(?:y|ing)? (?:to|address)\b|"
    r"\bestimated (?:delivery|arrival)\b|\barriving\b|\bexpected delivery\b|"
    r"\b(?:when|once) (?:it|they|your (?:order|item|items|package)) ships?\b|\bwe'll (?:let you know|email you|send you)[^.]{0,60}\bship",
    re.I,
)
#: A store's shipping notice has to show at least one of these besides its subject.
SHIPPING_EVIDENCE = re.compile(
    r"\btrack(?:ing)?\b|\bcarrier\b|\bshipped (?:via|with|by)\b|\bpackage\b|\bshipment\b|\bdeliver", re.I
)

# --- numbers -------------------------------------------------------------------------------

_UPS = re.compile(r"(?<![0-9A-Z])1Z(?: ?[0-9A-Z]){16}(?![0-9A-Z])")
#: 20, 22, 24 or 26 digits, printed whole or in groups of four.
_USPS = re.compile(r"(?<!\d)(?:420\d{5}(?:\d{4})?)?(9[2-5]\d{2}(?: ?\d{4}){4,5}(?: ?\d{2})?)(?!\d)")
_USPS_INTL = re.compile(r"(?<![A-Z0-9])([A-Z]{2}\d{9}US)(?![A-Z0-9])")
_AMAZON = re.compile(r"(?<![A-Z0-9])(TBA\d{12})(?!\d)")
_LASERSHIP = re.compile(r"(?<![A-Z0-9])(1LS[0-9A-Z]{12,20})(?![0-9A-Z])")
_ONTRAC = re.compile(r"(?<![A-Z0-9])([CD]\d{14})(?!\d)")
_DHL_ECOM = re.compile(r"(?<![A-Z0-9])((?:GM|JD)\d{16,18})(?!\d)")
#: FedEx (12/15/20 digits) and DHL (10 digits) numbers are plain digits: only near a word
#: that says so (or in a carrier's tracking link).
_CONTEXT_NUMBER = re.compile(
    r"(?P<ctx>fedex|dhl|tracking(?: number| no\.?| #| id)?|trk(?:nbr)?|tracknumbers?|trackingnumbers?|tracking_?numbers?|awb|waybill)"
    r"[^0-9A-Za-z]{0,30}(?:[A-Za-z ]{0,12}[^0-9A-Za-z]{0,4})?(?P<num>\d{20}|\d{15}|\d{12}|\d{10})(?!\d)",
    re.I,
)
_GENERIC_TRACKING = re.compile(r"\btracking (?:number|#|no\.?|id)\s*[:#]?\s*#?\s*([A-Z0-9]{10,34})\b", re.I)
_AMAZON_ORDER = re.compile(r"(?<!\d)(\d{3}-\d{7}-\d{7})(?!\d)")
_ORDER = re.compile(r"\border\s*(?:#|number|no\.?|num|id)?\s*[:#]?\s*#?\s*([A-Z0-9][A-Z0-9-]{3,24})\b", re.I)

_CARRIER_LINK = (
    (re.compile(r"\bups\.com/", re.I), "ups"),
    (re.compile(r"\busps\.com/", re.I), "usps"),
    (re.compile(r"\bfedex\.com/", re.I), "fedex"),
    (re.compile(r"\bdhl\.com/", re.I), "dhl"),
    (re.compile(r"\bontrac\.com/", re.I), "ontrac"),
    (re.compile(r"\blasership\.com/", re.I), "lasership"),
)
_CARRIER_MENTION = (
    (re.compile(r"\bUPS\b"), "ups"),
    (re.compile(r"\bUSPS\b|\b(?:U\.S\.|United States) Postal Service\b", re.I), "usps"),
    (re.compile(r"\bfed ?ex\b", re.I), "fedex"),
    (re.compile(r"\bDHL\b"), "dhl"),
    (re.compile(r"\bontrac\b", re.I), "ontrac"),
    (re.compile(r"\blasership\b", re.I), "lasership"),
    (re.compile(r"\bamazon logistics\b", re.I), "amazon"),
)

# --- dates ---------------------------------------------------------------------------------

_WD = r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|tues|thurs|thur|mon|tue|wed|thu|fri|sat|sun"
_MON = r"january|february|march|april|june|july|august|september|october|november|december|sept|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}

DATE = re.compile(
    r"(?:(?P<rel>today|tonight|tomorrow)"
    rf"|(?:(?:{_WD})\.?,?\s+)?(?P<mon>{_MON})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(?P<year>\d{{4}}))?"
    rf"|(?:(?:{_WD})\.?,?\s+)?(?P<dnum>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<mon2>{_MON})\.?(?:,?\s+(?P<year2>\d{{4}}))?"
    rf"|(?:(?:{_WD})\.?,?\s+)?(?P<m>\d{{1,2}})/(?P<d>\d{{1,2}})(?:/(?P<y>\d{{4}}|\d{{2}}))?"
    rf"|(?P<wd>{_WD})\.?)(?![\w/])",
    re.I,
)
#: Words that introduce an expected date.
ANCHOR = re.compile(
    r"\b(?:arriving|arrives|arrive|arrival|expected|estimated|scheduled\s+(?:for\s+)?delivery|"
    r"scheduled\s+to\s+(?:arrive|be\s+delivered)|delivery\s+(?:date|day|by|on|window)|deliver(?:ed)?\s+(?:by|on)|"
    r"get\s+it\s+by|guaranteed|should\s+arrive|will\s+(?:arrive|be\s+delivered)|out\s+for\s+delivery|due)\b",
    re.I,
)
#: What may sit between an anchor and its date ("Expected Delivery on", "arriving by 9:00pm").
FILLER = re.compile(
    r"(?:[\s:,\-–—]+|\b(?:on|by|between|is|date|day|delivery|arrival|for|of|the|now|to|be|delivered|arrive|window|as|early|late|soon|"
    r"originally|new|updated|time|expected|estimated|your|package|order|shipment)\b"
    r"|\b\d{1,2}(?::\d{2})?\s*[ap]\.?\s*m\b\.?|\b(?:before|after|until)\b)*",
    re.I,
)
RANGE_JOIN = re.compile(r"\s*(?:-|–|—|\bto\b|\bthrough\b|\bthru\b|\band\b)\s*", re.I)
BARE_DAY = re.compile(r"(?P<day>\d{1,2})(?:st|nd|rd|th)?(?![\w/:])(?!\s*[ap]\.?m\b)", re.I)


# --- reading a message ---------------------------------------------------------------------


@dataclass
class Mail:
    """What the parser reads from one Gmail message."""

    msg_id: str
    thread_id: str
    at: dt.datetime  # when Gmail got it (UTC, aware)
    labels: set[str]
    headers: dict[str, list[str]]  # lower-case name -> values
    subject: str
    from_name: str
    from_addr: str
    text: str  # body as text (plain, else stripped HTML), cleaned
    links: str = ""  # every link in the body, one per line
    domain: str = field(init=False)

    def __post_init__(self) -> None:
        self.domain = self.from_addr.rpartition("@")[2].lower().strip(">. ")

    @property
    def day(self) -> dt.date:
        """The email's date in the household's zone (what "tomorrow" is relative to)."""
        return self.at.astimezone(HOUSEHOLD_TZ).date()


class _HtmlText(HTMLParser):
    """HTML -> text, keeping line breaks at block tags and every link's address."""

    BLOCK = {"br", "p", "div", "tr", "td", "th", "li", "ul", "ol", "table", "h1", "h2", "h3", "h4", "h5", "h6", "section", "hr", "center"}
    SKIP = {"script", "style", "head", "title"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self._skip += 1
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(markup: str) -> tuple[str, list[str]]:
    """The visible text of an HTML body and the addresses of its links."""
    parser = _HtmlText()
    try:
        parser.feed(markup)
        parser.close()
    except Exception:  # a broken body is read as far as it goes
        pass
    return "".join(parser.parts), parser.links


_INVISIBLE = re.compile("[​-‏͏⁠-⁤﻿­]")


def clean_text(text: str) -> str:
    """Invisible padding out, spaces collapsed, at most one blank line in a row."""
    text = _INVISIBLE.sub("", text).replace("\xa0", " ").replace("\r", "")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _decode_header(value: str) -> str:
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _b64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _charset(part: dict) -> str:
    for h in part.get("headers") or []:
        if str(h.get("name", "")).lower() == "content-type":
            m = re.search(r"charset=\"?([\w.-]+)", str(h.get("value", "")), re.I)
            if m:
                return m.group(1)
    return "utf-8"


def _parts(part: dict, plain: list[str], markup: list[str]) -> None:
    mime = str(part.get("mimeType", "")).lower()
    for child in part.get("parts") or []:
        _parts(child, plain, markup)
    data = (part.get("body") or {}).get("data")
    if not data or mime not in ("text/plain", "text/html"):
        return
    try:
        raw = _b64(data)
    except (ValueError, TypeError):
        return
    try:
        text = raw.decode(_charset(part), errors="replace")
    except LookupError:
        text = raw.decode("utf-8", errors="replace")
    (plain if mime == "text/plain" else markup).append(text)


def read_mail(msg: dict) -> Mail:
    """A Gmail API message (format=full) as a `Mail`."""
    payload = msg.get("payload") or {}
    headers: dict[str, list[str]] = {}
    for h in payload.get("headers") or []:
        headers.setdefault(str(h.get("name", "")).lower(), []).append(str(h.get("value", "")))
    subject = _decode_header((headers.get("subject") or [""])[0])
    name, addr = parseaddr(_decode_header((headers.get("from") or [""])[0]))
    plain: list[str] = []
    markup: list[str] = []
    _parts(payload, plain, markup)
    text = "\n".join(plain)
    links: list[str] = re.findall(r"https?://[^\s<>\"')\]]+", text)
    for m in markup:
        html_text, html_links = html_to_text(m)
        links.extend(html_links)
        # A short plain part is usually "view this email in a browser": read the HTML too.
        if len(text) < 400:
            text += "\n" + html_text
    try:
        at = dt.datetime.fromtimestamp(int(msg.get("internalDate", "0")) / 1000, dt.timezone.utc)
    except (TypeError, ValueError):
        at = dt.datetime.fromtimestamp(0, dt.timezone.utc)
    return Mail(
        msg_id=str(msg.get("id", "")),
        thread_id=str(msg.get("threadId", "") or msg.get("id", "")),
        at=at,
        labels=set(msg.get("labelIds") or []),
        headers=headers,
        subject=clean_text(subject),
        from_name=clean_text(name),
        from_addr=addr.strip(),
        text=clean_text(text)[:BODY_CHARS],
        links="\n".join(links),
    )


# --- small helpers -------------------------------------------------------------------------


def digest(value: str) -> str:
    """First 16 hex of SHA-256: how a tracking/order number or thread id leaves this module."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _domain_is(domain: str, base: str) -> bool:
    return domain == base or domain.endswith("." + base)


def _carrier_domain(domain: str) -> str | None:
    for base, carrier in CARRIER_DOMAINS.items():
        if _domain_is(domain, base):
            return carrier
    return None


def registrable(domain: str) -> str:
    """The last two labels of a domain (good enough for the stores that mail us)."""
    labels = [p for p in domain.lower().split(".") if p]
    return ".".join(labels[-2:]) if len(labels) >= 2 else domain.lower()


def _addresses(mail: Mail) -> set[str]:
    values: list[str] = []
    for name in ADDRESS_HEADERS:
        values.extend(_decode_header(v) for v in mail.headers.get(name, []))
    return {addr.strip().lower() for _, addr in getaddresses(values) if addr}


def _auth_failed(mail: Mail) -> bool:
    """Gmail's own Authentication-Results say the sender is not who it claims to be."""
    results = " ".join(mail.headers.get("authentication-results", [])).lower()
    if not results:
        return False
    if "dmarc=fail" in results:
        return True
    return "dkim=pass" not in results and "spf=pass" not in results


# --- status, dates, numbers ----------------------------------------------------------------


#: Amazon/Walmart-style subjects: the status, a colon, then item names (which may hold any
#: word at all, "delivered" included). Only the part before the colon is read.
_STATUS_PREFIX = re.compile(
    r"^\s*(?:ordered|shipped|out for delivery|delivered|arriving[^:]{0,24}|arrived|delayed|running late)\s*:", re.I
)
_QUOTED = re.compile("\"[^\"]*\"|\u201c[^\u201d]*\u201d")


def subject_core(subject: str) -> str:
    """The part of a subject that says what happened, without quoted item names."""
    m = _STATUS_PREFIX.match(subject)
    return m.group(0) if m else _QUOTED.sub(" ", subject)


def status_of(mail: Mail, carrier_sender: bool) -> str | None:
    """The status this email reports, or None when it isn't a shipping notice."""
    subject = subject_core(mail.subject)
    if not subject or NEGATIVE_SUBJECT.search(subject):
        return None
    for pattern, status in SUBJECT_RULES:
        if pattern.search(subject):
            return status
    head = mail.text[:3000]
    if UPDATE_SUBJECT.search(subject) or carrier_sender:
        for pattern, status in BODY_RULES:
            if pattern.search(head):
                return status
        return None
    if ORDERED_SUBJECT.search(subject):
        return "ordered"
    return None


def _resolve(m: re.Match[str], ref: dt.date) -> dt.date | None:
    """The date one DATE match names, relative to the email's date `ref`."""
    g = m.groupdict()
    try:
        if g["rel"]:
            return ref + dt.timedelta(days=1 if g["rel"].lower() == "tomorrow" else 0)
        if g["wd"]:
            want = WEEKDAYS[g["wd"].lower()[:3]]
            return ref + dt.timedelta(days=(want - ref.weekday()) % 7)
        if g["mon"] or g["mon2"]:
            month = MONTHS[(g["mon"] or g["mon2"]).lower()[:3]]
            day = int(g["day"] or g["dnum"])
            year = g["year"] or g["year2"]
        else:
            month, day, year = int(g["m"]), int(g["d"]), g["y"]
            if year and len(year) == 2:
                year = "20" + year
        if year:
            return dt.date(int(year), month, day)
        return _nearest_year(month, day, ref)
    except (ValueError, KeyError, TypeError):
        return None


def _nearest_year(month: int, day: int, ref: dt.date) -> dt.date | None:
    """A month and day without a year, placed in the year that makes it nearest `ref`.

    A December email naming "Jan 3" means next January; a January email naming "Dec 30"
    means last December.
    """
    for year in (ref.year, ref.year + 1, ref.year - 1):
        try:
            candidate = dt.date(year, month, day)
        except ValueError:
            continue
        if ref - dt.timedelta(days=60) <= candidate <= ref + dt.timedelta(days=300):
            return candidate
    return None


def _date_range_at(text: str, pos: int, ref: dt.date) -> tuple[dt.date, dt.date | None] | None:
    m = DATE.match(text, pos)
    if not m:
        return None
    start = _resolve(m, ref)
    if not start:
        return None
    end = None
    join = RANGE_JOIN.match(text, m.end())
    if join:
        m2 = DATE.match(text, join.end())
        if m2 and not m2.group("rel"):
            end = _resolve(m2, start)
        else:
            bare = BARE_DAY.match(text, join.end())
            if bare and (m.group("mon") or m.group("mon2") or m.group("m")):
                day = int(bare.group("day"))
                year, month = start.year, start.month
                if day < start.day:  # "Dec 30 - 2": into the next month
                    year, month = (year + 1, 1) if month == 12 else (year, month + 1)
                try:
                    end = dt.date(year, month, day)
                except ValueError:
                    end = None
    if end is not None and not (start <= end <= start + dt.timedelta(days=30)):
        end = None
    return start, (end if end != start else None)


def expected_of(mail: Mail) -> tuple[dt.date | None, dt.date | None]:
    """The expected delivery day (and the range's last day) this email gives, if any."""
    ref = mail.day
    for text in (_QUOTED.sub(" ", mail.subject), mail.text):
        for anchor in ANCHOR.finditer(text):
            filler = FILLER.match(text, anchor.end())
            pos = filler.end() if filler else anchor.end()
            if pos - anchor.end() > 60:
                continue
            found = _date_range_at(text, pos, ref)
            if not found:
                continue
            start, end = found
            if ref - dt.timedelta(days=EXPECTED_PAST_DAYS) <= start <= ref + dt.timedelta(days=EXPECTED_FUTURE_DAYS):
                return start, end
    return None, None


def tracking_numbers(text: str, links: str) -> dict[str, str]:
    """Tracking numbers in an email -> the carrier their shape (or context) says, else ''."""
    found: dict[str, str] = {}
    blob = text + "\n" + links

    def add(number: str, carrier: str) -> None:
        number = re.sub(r"[\s-]", "", number).upper()
        if len(number) >= 10 and any(c.isdigit() for c in number):
            found.setdefault(number, carrier)
            if carrier and not found[number]:
                found[number] = carrier

    for m in _UPS.finditer(blob):
        if len(m.group(0).replace(" ", "")) == 18:
            add(m.group(0), "ups")
    for m in _USPS.finditer(blob):
        add(m.group(1), "usps")
    for m in _USPS_INTL.finditer(blob):
        add(m.group(1), "usps")
    for m in _AMAZON.finditer(blob):
        add(m.group(1), "amazon")
    for m in _LASERSHIP.finditer(blob):
        add(m.group(1), "lasership")
    if "ontrac" in blob.lower():  # a C/D + 14 digits shape is too common to trust alone
        for m in _ONTRAC.finditer(blob):
            add(m.group(1), "ontrac")
    for m in _DHL_ECOM.finditer(blob):
        add(m.group(1), "dhl")
    for m in _CONTEXT_NUMBER.finditer(blob):
        ctx, num = m.group("ctx").lower(), m.group("num")
        if any(num in k for k in found):  # part of a number already found (TBA..., 1Z...)
            continue
        if ctx.startswith("fedex") or ctx == "trknbr" or "fedex" in blob[max(0, m.start() - 80) : m.end() + 80].lower():
            add(num, "fedex" if len(num) in (12, 15, 20) else "")
        elif ctx in ("dhl", "awb", "waybill") and len(num) == 10:
            add(num, "dhl")
        elif len(num) in (12, 15, 20):
            add(num, "")
    for m in _GENERIC_TRACKING.finditer(text):
        num = m.group(1).upper()
        if sum(c.isdigit() for c in num) >= 6 and not any(num in k or k in num for k in found):
            add(num, "")
    return found


def order_number(mail: Mail) -> str | None:
    """The order number this email names (subject first), scoped by store."""
    for text in (mail.subject, mail.text):
        m = _AMAZON_ORDER.search(text)
        if m:
            return "amazon:" + m.group(1)
        for m in _ORDER.finditer(text):
            num = m.group(1).upper().strip("-")
            if sum(c.isdigit() for c in num) >= 3:
                return registrable(mail.domain) + ":" + num
    return None


def carrier_hint(text: str, links: str) -> str | None:
    """The carrier a store's email names, when it names exactly one (links first)."""
    for source, rules in ((links, _CARRIER_LINK), (text, _CARRIER_MENTION)):
        named = {carrier for pattern, carrier in rules if pattern.search(source)}
        if len(named) == 1:
            return named.pop()
    return None


_STORE_NOISE = re.compile(
    r"(?:[\s\-–|:,.]*\b(?:orders?|order updates?|shipping|shipments?|ship confirm(?:ation)?|shipment tracking|tracking|"
    r"notifications?|updates?|customer (?:service|care|support)|support|team|transactions?|deliver(?:y|ies)|"
    r"no-?reply|do not reply|alerts?|confirmations?|e-?mail|mail|receipts?|news)\b\.?|\.com\b)\s*$",
    re.I,
)


def store_name(mail: Mail) -> str | None:
    """The merchant's display name (sender name minus "Orders", "Shipping"...), at most 40 chars."""
    name = re.sub(r"\s+via\s+.*$", "", mail.from_name.strip().strip("\"'"), flags=re.I)
    for _ in range(4):
        trimmed = _STORE_NOISE.sub("", name).strip(" -–|:,.")
        if trimmed == name:
            break
        name = trimmed
    if not name or "@" in name:
        base = registrable(mail.domain)
        if not base or base in PLATFORM_DOMAINS:
            return None
        name = base.split(".")[0].capitalize()
    return name[:STORE_CHARS].strip() or None


# --- one email -> notices ------------------------------------------------------------------


def _notice(mail: Mail, **fields: object) -> dict:
    base = {
        "at": int(mail.at.timestamp()),
        "thread": digest("thread:" + mail.thread_id),
        "carrier": None,
        "carrier_rank": 0,
        "status": None,
        "expected": None,
        "expected_end": None,
        "tracking": [],
        "order": None,
        "store": None,
        "anon": False,
    }
    base.update(fields)
    return base


def _digest_notices(mail: Mail) -> list[dict]:
    """USPS Informed Delivery's daily digest: packages expected today (or the day it names)."""
    numbers = [n for n, carrier in tracking_numbers(mail.text, "").items() if carrier == "usps"]
    day = mail.day
    notices = [
        _notice(mail, carrier="usps", carrier_rank=3, status="shipped", expected=day.isoformat(), tracking=[digest(n)])
        for n in numbers
    ]
    m = re.search(r"\b(\d{1,2})\s+packages?\s+(?:expected|arriving|scheduled)[^.\n]{0,25}\btoday\b", mail.text, re.I) or re.search(
        r"\bpackages?\s*\((\d{1,2})\)", mail.text, re.I
    )
    count = int(m.group(1)) if m else 0
    for i in range(max(0, count - len(numbers))):
        notices.append(
            _notice(mail, carrier="usps", carrier_rank=3, status="shipped", expected=day.isoformat(), anon=True, thread=digest(f"digest:{mail.msg_id}:{i}"))
        )
    return notices


def notices_from_mail(mail: Mail, exclude: set[str]) -> list[dict]:
    """What one email says about packages (usually one notice, often none)."""
    if mail.labels & DROP_LABELS:
        return []
    if exclude and _addresses(mail) & exclude:
        return []
    domain = mail.domain
    if not domain or registrable(domain) in FREE_MAIL or any(_domain_is(domain, d) for d in DENY_DOMAINS):
        return []
    if mail.from_addr.lower().partition("@")[0] in DENY_LOCAL_PARTS:
        return []
    if _auth_failed(mail):
        return []
    carrier_sender = _carrier_domain(domain)
    if not carrier_sender and CARRIER_BRAND.search(mail.from_name):
        return []  # says it is a carrier, isn't mailing from one
    if carrier_sender == "usps" and re.search(r"\bdaily digest\b|\binformed delivery\b", mail.subject, re.I):
        return _digest_notices(mail)

    status = status_of(mail, bool(carrier_sender))
    if status is None:
        return []
    numbers = tracking_numbers(_QUOTED.sub(" ", mail.subject) + "\n" + mail.text, mail.links)
    order = order_number(mail)
    expected, expected_end = expected_of(mail)
    if not carrier_sender:
        if status == "ordered":
            if not order or not SHIPPING_INTENT.search(mail.text):
                return []
        # A store's notice names its order or a tracking number (marketing "shipped free,
        # get it by Friday" names neither), and says something about the shipment.
        elif not (numbers or order) or not (numbers or expected or SHIPPING_EVIDENCE.search(mail.text)):
            return []

    carrier, rank = None, 0
    if carrier_sender:
        carrier, rank = carrier_sender, 3
    elif any(numbers.values()):
        carrier, rank = next(c for c in numbers.values() if c), 2
    else:
        hint = carrier_hint(mail.text, mail.links)
        if hint:
            carrier, rank = hint, 1
        elif _domain_is(domain, "amazon.com"):
            carrier, rank = "amazon", 1
    return [
        _notice(
            mail,
            carrier=carrier,
            carrier_rank=rank,
            status=status,
            expected=expected.isoformat() if expected else None,
            expected_end=expected_end.isoformat() if expected_end else None,
            tracking=sorted(digest(n) for n in numbers),
            order=digest(order) if order else None,
            store=None if carrier_sender else store_name(mail),
        )
    ]


def notices_from_message(msg: dict, exclude: set[str]) -> list[dict]:
    """A Gmail API message (format=full) -> its notices. `exclude`: lower-case addresses."""
    return notices_from_mail(read_mail(msg), exclude)


# --- notices -> packages -------------------------------------------------------------------


class _Groups:
    """Union-find over string keys."""

    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, key: str) -> str:
        self.parent.setdefault(key, key)
        while self.parent[key] != key:
            self.parent[key] = self.parent[self.parent[key]]
            key = self.parent[key]
        return key

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def _iso(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _summarise(group: list[dict], show_store: bool) -> dict:
    group.sort(key=lambda n: n["at"])
    latest = group[-1]
    delivered = [n for n in group if n["status"] == "delivered"]
    # Latest email wins, except that nothing un-delivers a package (a store's "shipped" can
    # arrive after the carrier's "delivered").
    status = "delivered" if delivered else latest["status"]
    tracking = sorted({t for n in group for t in n["tracking"]})
    orders = [n["order"] for n in group if n["order"]]
    pid = tracking[0] if tracking else (orders[-1] if orders else latest["thread"])
    best = max(group, key=lambda n: (n["carrier_rank"], n["at"]))
    carrier = best["carrier"] if best["carrier"] in CARRIERS else "other"
    expected = expected_end = None
    if status != "delivered":
        dated = [n for n in group if n["expected"]]
        if dated:
            expected, expected_end = dated[-1]["expected"], dated[-1]["expected_end"]
        if status == "out_for_delivery" and (not dated or dated[-1]["at"] < latest["at"]):
            expected = dt.datetime.fromtimestamp(latest["at"], HOUSEHOLD_TZ).date().isoformat()
            expected_end = None
    stores = [n["store"] for n in group if n["store"]]
    return {
        "id": pid,
        "carrier": carrier,
        "status": status,
        "expected": expected,
        "expected_end": expected_end,
        "delivered_at": _iso(delivered[0]["at"]) if delivered else None,
        "store": (stores[-1][:STORE_CHARS] if stores else None) if show_store else None,
        "_activity": latest["at"],
        "_delivered_ts": delivered[0]["at"] if delivered else None,
    }


def _keep(pkg: dict, now: dt.datetime, days: int) -> bool:
    activity = dt.datetime.fromtimestamp(pkg["_activity"], dt.timezone.utc)
    if now - activity > dt.timedelta(days=days):
        return False
    if pkg["status"] == "delivered":
        return now - dt.datetime.fromtimestamp(pkg["_delivered_ts"], dt.timezone.utc) <= DELIVERED_KEEP
    if pkg["status"] == "ordered" and now - activity > ORDERED_KEEP:
        return False
    last_day = pkg["expected_end"] or pkg["expected"]
    if last_day:
        today = now.astimezone(HOUSEHOLD_TZ).date()
        if dt.date.fromisoformat(last_day) + dt.timedelta(days=EXPECTED_GRACE_DAYS) < today:
            return False
    return True


def build_packages(notices: list[dict], now: dt.datetime, *, days: int = 21, show_store: bool = False) -> list[dict]:
    """Notices -> the packages to push: grouped, decided, filtered, newest activity first."""
    groups = _Groups()
    key_of: dict[int, str] = {}
    tracked_orders: dict[str, set[str]] = {}
    named = [n for n in notices if not n.get("anon")]
    for i, n in enumerate(named):
        if n["tracking"]:
            first = "t:" + n["tracking"][0]
            for t in n["tracking"][1:]:
                groups.union(first, "t:" + t)
            key_of[i] = first
    for i, n in enumerate(named):
        if i in key_of and n["order"]:
            tracked_orders.setdefault(n["order"], set()).add(key_of[i])
    for i, n in enumerate(named):
        if i in key_of:
            continue
        if n["order"]:
            roots = {groups.find(k) for k in tracked_orders.get(n["order"], set())}
            if len(roots) > 1:
                continue  # an order shipped in several packages: which one is unknowable
            key_of[i] = roots.pop() if roots else "o:" + n["order"]
        else:
            key_of[i] = "h:" + n["thread"]
    by_root: dict[str, list[dict]] = {}
    for i, key in key_of.items():
        by_root.setdefault(groups.find(key), []).append(named[i])
    packages = [_summarise(g, show_store) for g in by_root.values()]

    # The digest's count of packages without a number: only those not already on the list.
    usps_by_day: dict[str, int] = {}
    for p in packages:
        if p["carrier"] == "usps" and p["expected"]:
            usps_by_day[p["expected"]] = usps_by_day.get(p["expected"], 0) + 1
    anon_by_day: dict[str, list[dict]] = {}
    for n in notices:
        if n.get("anon"):
            anon_by_day.setdefault(n["expected"], []).append(n)
    for day, anon in anon_by_day.items():
        # Several digests may mention the same day: the latest one's count is the one.
        latest_at = max(n["at"] for n in anon)
        latest = [n for n in anon if n["at"] == latest_at]
        for n in latest[usps_by_day.get(day, 0) :]:
            packages.append(_summarise([n], show_store))

    kept = [p for p in packages if _keep(p, now, days)]
    kept.sort(key=lambda p: p["_activity"], reverse=True)
    return [{k: v for k, v in p.items() if not k.startswith("_")} for p in kept[:MAX_PACKAGES]]
