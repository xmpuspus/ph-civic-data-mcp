"""Read official PAGASA public warnings in Common Alerting Protocol format."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

import httpx

from ph_civic_data_mcp.utils.http import CLIENT, fetch_with_retry

CAP_FEED_URL = "https://publicalert.pagasa.dost.gov.ph/feeds/"
CAP_LICENSE = "PAGASA official public warning"
MAX_CAP_DOCUMENTS = 24
MAX_XML_SIZE = 2_000_000
_CAP_HOST = "publicalert.pagasa.dost.gov.ph"
_CAP_NAMESPACES = {"urn:oasis:names:tc:emergency:cap:1.2", "urn:oasis:names:tc:emergency:cap:1.1"}


class CapFormatError(ValueError):
    """The warning feed did not provide a trustworthy snapshot."""


def parse_timestamp(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse_xml(content: bytes) -> ElementTree.Element:
    if len(content) > MAX_XML_SIZE:
        raise CapFormatError("The warning XML exceeds the size limit.")
    try:
        data = content.decode("utf-8-sig")
        if "<!DOCTYPE" in data.upper() or "<!ENTITY" in data.upper():
            raise CapFormatError("The warning XML declares an XML entity.")
        return ElementTree.fromstring(data)
    except (UnicodeError, ElementTree.ParseError) as exc:
        raise CapFormatError("PAGASA returned unreadable warning XML.") from exc


def _cap_url(url: str, base: str = CAP_FEED_URL) -> str:
    absolute = urljoin(base, url)
    try:
        parts = urlsplit(absolute)
        if (
            parts.scheme == "https"
            and parts.hostname == _CAP_HOST
            and parts.port in {None, 443}
            and parts.username is None
            and parts.password is None
        ):
            return absolute
    except ValueError:
        pass
    raise CapFormatError("The alert feed listed a document outside its official HTTPS host.")


async def _download(url: str) -> bytes:
    current = _cap_url(url)
    for _ in range(4):
        response = await fetch_with_retry(
            CLIENT, "GET", current, follow_redirects=False, timeout=httpx.Timeout(8.0)
        )
        if response.has_redirect_location:
            current = _cap_url(response.headers["location"], current)
            continue
        response.raise_for_status()
        return response.content
    raise CapFormatError("The warning endpoint returned too many redirects.")


def _message(element: ElementTree.Element, url: str) -> dict:
    namespace, _, localname = element.tag.removeprefix("{").partition("}")
    if localname != "alert" or namespace not in _CAP_NAMESPACES:
        raise CapFormatError("An alert document lacks the expected CAP namespace.")

    def value(node: ElementTree.Element, name: str) -> str:
        return (node.findtext(f"{{{namespace}}}{name}") or "").strip()

    def unqualified(name: str) -> str:
        return value(element, name)

    sent = parse_timestamp(unqualified("sent"))
    sender = unqualified("sender")
    identifier = unqualified("identifier")
    msg_type = unqualified("msgType")
    if not all((sender, identifier, sent)):
        raise CapFormatError("A warning record is missing its sender, identifier, or sent time.")
    if unqualified("status") != "Actual" or unqualified("scope") != "Public":
        return {}
    if msg_type not in {"Alert", "Update", "Cancel"}:
        return {}
    references = []
    for reference in unqualified("references").split():
        parts = reference.split(",")
        if len(parts) == 3 and parts[0] == sender:
            references.append((parts[0], parts[1]))

    rows: list[dict] = []
    invalid = False
    infos = element.findall(f"{{{namespace}}}info")
    info_languages = {value(info, "language").lower() for info in infos}
    if msg_type != "Cancel":
        for info in infos:
            if any(lang.startswith("en") for lang in info_languages):
                if not value(info, "language").lower().startswith("en"):
                    continue
            # CAP defaults effective to the message's sent time. The event
            # can start later or already be underway when the warning is sent.
            effective = parse_timestamp(value(info, "effective") or sent.isoformat())
            raw_onset = value(info, "onset")
            onset = parse_timestamp(raw_onset)
            expires = parse_timestamp(value(info, "expires"))
            event = value(info, "event")
            affected_areas = []
            for area in info.findall(f"{{{namespace}}}area"):
                name = value(area, "areaDesc") or None
                codes = []
                for geocode in area.findall(f"{{{namespace}}}geocode"):
                    code = value(geocode, "value")
                    if value(geocode, "valueName").casefold() == "psgc" and re.fullmatch(
                        r"[0-9]{9,10}", code
                    ):
                        codes.append(code)
                if name or codes:
                    affected_areas.append({"area_description": name, "psgc_codes": codes})
            if (
                not event
                or not effective
                or not expires
                or not affected_areas
                or expires <= effective
                or (raw_onset and onset is None)
            ):
                invalid = True
                continue
            rows.append(
                {
                    "identifier": identifier,
                    "sender": sender,
                    "event": event,
                    "headline": value(info, "headline") or None,
                    "severity": value(info, "severity") or None,
                    "areas": [
                        area["area_description"]
                        for area in affected_areas
                        if area["area_description"]
                    ],
                    "psgc_codes": [code for area in affected_areas for code in area["psgc_codes"]],
                    "affected_areas": affected_areas,
                    "issued_at": sent.isoformat(),
                    "effective_at": effective.isoformat(),
                    "onset_at": onset.isoformat() if onset else None,
                    "expires_at": expires.isoformat(),
                    "source": "PAGASA",
                    "source_url": url,
                    "license": CAP_LICENSE,
                }
            )
    return {
        "key": (sender, identifier),
        "type": msg_type,
        "sent": sent,
        "references": references,
        "rows": rows,
        "invalid": invalid or (msg_type != "Cancel" and not infos),
    }


async def fetch_cap_alerts(now: datetime) -> tuple[list[dict], bool]:
    """Return alerts active at now and whether every listed record parsed."""
    root = _parse_xml(await _download(CAP_FEED_URL))
    messages = []
    failed = False
    if _local(root.tag) == "alert":
        messages.append(_message(root, CAP_FEED_URL))
    elif _local(root.tag) in {"rss", "feed"}:
        channel = next((child for child in root if _local(child.tag) == "channel"), None)
        if _local(root.tag) == "rss" and channel is None:
            raise CapFormatError("The RSS response is missing its channel.")
        feed = channel if channel is not None else root
        entries = [item for item in feed if _local(item.tag) in {"item", "entry"}]
        targets: set[str] = set()
        for entry in entries:
            try:
                links = [
                    (link.get("href") or link.text or "").strip()
                    for link in entry
                    if _local(link.tag) == "link" and link.get("rel") in (None, "alternate")
                ]
                link = next(link for link in links if link)
                targets.add(_cap_url(link))
            except (StopIteration, CapFormatError):
                failed = True
        if len(targets) > MAX_CAP_DOCUMENTS:
            raise CapFormatError(
                "The feed lists more warning documents than the request can verify."
            )

        async def read(url: str) -> dict:
            return _message(_parse_xml(await _download(url)), url)

        fetched = await asyncio.gather(
            *(read(url) for url in sorted(targets)), return_exceptions=True
        )
        for item in fetched:
            if isinstance(item, BaseException):
                failed = True
            else:
                messages.append(item)
    else:
        raise CapFormatError("PAGASA returned an unrecognized warning feed.")

    actual = [message for message in messages if message and message["sent"] <= now]
    stale = {
        reference
        for message in actual
        if message["type"] in {"Cancel", "Update"}
        for reference in message["references"]
    }
    rows = [
        {**row, "data_retrieved_at": now.isoformat()}
        for message in actual
        if message["key"] not in stale
        for row in message["rows"]
        if datetime.fromisoformat(row["effective_at"])
        <= now
        < datetime.fromisoformat(row["expires_at"])
    ]
    complete = not failed and not any(message["invalid"] for message in actual)
    # A partially fetched feed may omit a cancellation. Only publish active alerts
    # after verifying the entire set of documents referenced by the feed.
    return (rows if complete else []), complete
