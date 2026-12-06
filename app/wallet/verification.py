from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from io import BytesIO
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

TELEBIRR_RECEIPT_ROOT = "https://transactioninfo.ethiotelecom.et/receipt/"
CBE_RECEIPT_HOSTS = {"mbreceipt.cbe.com.et", "mbreciept.cbe.com.et"}
CBE_RECEIPT_REDIRECT_HOSTS = CBE_RECEIPT_HOSTS | {"cbepay1.cbe.com.et"}
TELEBIRR_RECEIPT_HOSTS = {"transactioninfo.ethiotelecom.et"}


@dataclass(frozen=True)
class ReceiptVerification:
    status: str
    message: str
    verified: bool = False
    provider: str | None = None
    amount_etb: Decimal | None = None
    currency: str | None = None
    transaction_at: datetime | None = None
    payer_name: str | None = None
    receiver_name: str | None = None
    receiver_account: str | None = None
    verification_method: str | None = None


class _VisiblePageText(HTMLParser):
    _BLOCK_TAGS = {"address", "article", "br", "dd", "div", "dt", "footer", "h1", "h2", "h3", "li", "p", "section", "table", "td", "th", "tr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript"}:
            self._ignored_depth += 1
        if not self._ignored_depth and tag in self._BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._ignored_depth:
            self._ignored_depth -= 1
        if not self._ignored_depth and tag in self._BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth and data.strip():
            self.parts.append(data.strip())

    def text(self) -> str:
        return "\n".join(" ".join(part.split()) for part in self.parts if part.strip())


class DirectReceiptVerifier:
    """Reads public CBE or Telebirr receipt pages directly; errors stay in admin review."""

    def __init__(self, config: Settings) -> None:
        self.config = config

    async def verify(self, provider: str, transaction_id: str, submitted_text: str = "") -> ReceiptVerification:
        provider = provider.lower().strip()
        if provider not in {"cbe", "telebirr"}:
            return ReceiptVerification("MANUAL_REVIEW", "Unsupported payment provider.", provider=provider)
        urls = self._candidate_urls(provider, transaction_id, submitted_text)
        if not urls:
            reason = "The receipt page needs more information to look up this CBE transaction."
            return ReceiptVerification("MANUAL_REVIEW", reason, provider=provider)

        site_reachable = False
        direct_cbe_link = self._direct_cbe_link(submitted_text) if provider == "cbe" else None
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/129.0 Safari/537.36",
            "Accept": "text/html,application/pdf,*/*;q=0.8",
        }
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(7.0, connect=4.0), follow_redirects=False, headers=headers) as client:
                for candidate_url in urls:
                    url = candidate_url
                    allowed_hosts = CBE_RECEIPT_REDIRECT_HOSTS if provider == "cbe" else TELEBIRR_RECEIPT_HOSTS
                    response: httpx.Response | None = None
                    try:
                        for _ in range(4):
                            response = await client.get(url)
                            if response.status_code not in {301, 302, 303, 307, 308}:
                                break
                            location = response.headers.get("location")
                            if not location:
                                break
                            redirected = urlsplit(urljoin(str(response.url), location))
                            if (redirected.scheme != "https"
                                    or (redirected.hostname or "").lower() not in allowed_hosts
                                    or redirected.netloc.lower() not in allowed_hosts):
                                response = None
                                break
                            url = urljoin(str(response.url), location)
                    except httpx.HTTPError as exc:
                        logger.info("Provider receipt site could not be reached", extra={"provider": provider, "error_type": type(exc).__name__})
                        continue
                    if response is None or response.status_code != 200:
                        continue
                    final_host = (response.url.host or "").lower()
                    if final_host not in allowed_hosts:
                        continue
                    site_reachable = True
                    text = self._response_text(response)
                    receipt = self._parse_receipt(text)
                    is_direct_receipt = bool(direct_cbe_link and candidate_url == direct_cbe_link)
                    if not is_direct_receipt and not self._reference_matches(transaction_id, text):
                        continue
                    if not self._has_receipt_data(receipt):
                        continue
                    receipt_fields = {
                        "provider": provider,
                        "amount_etb": receipt["amount"],
                        "currency": receipt["currency"],
                        "transaction_at": receipt["transaction_at"],
                        "payer_name": receipt["payer_name"],
                        "receiver_name": receipt["receiver_name"],
                        "receiver_account": receipt["receiver_account"],
                        "verification_method": "official",
                    }
                    if not receipt["status_ok"]:
                        return ReceiptVerification(
                            "UNVERIFIED", "The official receipt does not show a completed payment.", **receipt_fields,
                        )
                    if not self._complete_receipt(receipt):
                        return ReceiptVerification(
                            "MANUAL_REVIEW", "The official receipt was found, but some details need admin review.", **receipt_fields,
                        )
                    discrepancies = self._compare_claimed_receipt(submitted_text, receipt)
                    if discrepancies:
                        return ReceiptVerification(
                            "MANUAL_REVIEW",
                            "The provider page and submitted receipt differ: " + "; ".join(discrepancies),
                            verified=True,
                            **receipt_fields,
                        )
                    return ReceiptVerification(
                        "VERIFIED",
                        "The provider receipt page matches the submitted transaction.",
                        verified=True,
                        **receipt_fields,
                    )
        except Exception as exc:
            logger.warning("Direct provider receipt check failed", extra={"provider": provider, "error_type": type(exc).__name__})

        claims = self._parse_receipt(submitted_text)
        submitted_time = claims.get("transaction_at")
        if submitted_time and not self._within_72_hours(submitted_time):
            return ReceiptVerification(
                "EXPIRED", "This receipt is outside the 72-hour payment window.",
                provider=provider, amount_etb=claims.get("amount"), currency=claims.get("currency"),
                transaction_at=submitted_time, payer_name=claims.get("payer_name"),
                receiver_name=claims.get("receiver_name"), receiver_account=claims.get("receiver_account"),
                verification_method="submitted",
            )
        if site_reachable:
            return ReceiptVerification(
                "MANUAL_REVIEW",
                "The provider page opened, but its receipt details could not be fully matched.",
                provider=provider,
                amount_etb=claims.get("amount"), currency=claims.get("currency"),
                transaction_at=submitted_time, payer_name=claims.get("payer_name"),
                receiver_name=claims.get("receiver_name"), receiver_account=claims.get("receiver_account"),
                verification_method="submitted" if self._has_receipt_data(claims) else None,
            )
        if self._has_receipt_data(claims):
            return ReceiptVerification(
                "MANUAL_REVIEW",
                "The provider receipt website could not be reached. Submitted receipt details were saved for admin review.",
                provider=provider, amount_etb=claims.get("amount"), currency=claims.get("currency"),
                transaction_at=submitted_time, payer_name=claims.get("payer_name"),
                receiver_name=claims.get("receiver_name"), receiver_account=claims.get("receiver_account"),
                verification_method="submitted",
            )
        return ReceiptVerification(
            "MANUAL_REVIEW",
            "The provider receipt website could not be reached. This top-up was sent to admin review.",
            provider=provider,
        )

    def _candidate_urls(self, provider: str, transaction_id: str, submitted_text: str) -> list[str]:
        reference = re.sub(r"[^A-Za-z0-9]", "", transaction_id)
        if not reference:
            return []
        if provider == "telebirr":
            return [TELEBIRR_RECEIPT_ROOT + quote(reference, safe="")]

        urls: list[str] = []
        direct_link = self._direct_cbe_link(submitted_text)
        if direct_link:
            urls.append(direct_link)
        source_url = re.search(r"https?://[^\s<>]+", submitted_text, flags=re.IGNORECASE)
        if source_url:
            parsed = urlsplit(source_url.group(0).rstrip(").,;]>}"))
            host = (parsed.hostname or "").lower()
            query = parse_qs(parsed.query)
            if host == "cbepay1.cbe.com.et" and parsed.path.startswith("/aureceipt"):
                tid = self._safe_parameter(query.get("TID", [reference])[0]) or reference
                phone = self._normalize_phone(query.get("PH", [None])[0]) or self._payer_phone(submitted_text)
                if phone:
                    urls.append("https://cbepay1.cbe.com.et/aureceipt?" + urlencode({"TID": tid, "PH": phone}))
            elif host in CBE_RECEIPT_HOSTS:
                path = parsed.path
                if re.fullmatch(r"/(?:v2/)?[A-Za-z0-9/_-]{6,100}", path):
                    account = query.get("acc", [""])[0]
                    query_suffix = "?" + urlencode({"acc": account}) if account.isdigit() and len(account) <= 24 else ""
                    urls.append(f"https://{host}{path}{query_suffix}")
        phone = self._payer_phone(submitted_text)
        if phone:
            urls.append("https://cbepay1.cbe.com.et/aureceipt?" + urlencode({"TID": reference, "PH": phone}))
        if len(reference) >= 16:
            urls.append(f"https://mbreceipt.cbe.com.et/v2/{quote(reference, safe='')}")
            urls.append(f"https://mbreciept.cbe.com.et/{quote(reference, safe='')}")
        return list(dict.fromkeys(urls))

    @staticmethod
    def _direct_cbe_link(text: str) -> str | None:
        match = re.search(
            r"https://(?:mbreceipt|mbreciept)\.cbe\.com\.et/(?:v2-)[A-Za-z0-9_-]{6,100}",
            text, flags=re.IGNORECASE,
        )
        if not match:
            return None
        return match.group(0).rstrip(".,;)]}>")

    @staticmethod
    def _within_72_hours(value: datetime) -> bool:
        now = datetime.now(timezone.utc)
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return now - timedelta(hours=72) <= value.astimezone(timezone.utc) <= now

    @staticmethod
    def _safe_parameter(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        cleaned = re.sub(r"[^A-Za-z0-9]", "", value)
        return cleaned if 6 <= len(cleaned) <= 80 else None

    @staticmethod
    def _normalize_phone(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        digits = re.sub(r"\D", "", value)
        if digits.startswith("0") and len(digits) == 10:
            digits = "251" + digits[1:]
        if re.fullmatch(r"2519\d{8}", digits):
            return digits
        return None

    def _payer_phone(self, text: str) -> str | None:
        explicit = re.search(r"(?:PH|phone|mobile|payer\s*(?:phone|number))\s*[:=]?\s*(\+?251[\s-]?9[\d\s-]{7,12}|09[\d\s-]{8,12})", text, flags=re.IGNORECASE)
        if explicit:
            normalized = self._normalize_phone(explicit.group(1))
            if normalized:
                return normalized
        for candidate in re.findall(r"(?<!\d)(?:\+?251[\s-]?9[\d\s-]{7,12}|09[\d\s-]{8,12})(?!\d)", text):
            normalized = self._normalize_phone(candidate)
            if normalized:
                return normalized
        return None

    @staticmethod
    def _response_text(response: httpx.Response) -> str:
        content_type = response.headers.get("content-type", "").lower()
        if "pdf" in content_type or response.content.startswith(b"%PDF"):
            from pypdf import PdfReader
            reader = PdfReader(BytesIO(response.content))
            return "\n".join(page.extract_text() or "" for page in reader.pages)
        parser = _VisiblePageText()
        parser.feed(response.text)
        return parser.text()

    def _parse_receipt(self, text: str) -> dict[str, Any]:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        payer_raw = self._labeled_value(lines, (
            "Payer Name", "Sender Name", "Customer Name", "Debit Account", "From",
        ))
        receiver_raw = self._labeled_value(lines, (
            "Credited Party Name", "Receiver Name", "Beneficiary Name", "To",
        ))
        if not receiver_raw:
            receiver_raw = self._labeled_value(lines, ("Credit Account",))
        receiver_account_raw = self._labeled_value(lines, (
            "Credited Party Account No", "Credited Party Account Number", "Receiver Account", "Credit Account Number", "Credit Account",
        ))
        payer_name, _payer_account = self._split_account_name(payer_raw)
        receiver_name, receiver_account = self._split_account_name(receiver_raw)
        if receiver_account_raw:
            account_name, account_value = self._split_account_name(receiver_account_raw)
            if account_value:
                receiver_account = account_value[:80]
            elif re.search(r"\d", receiver_account_raw):
                receiver_account = receiver_account_raw[:80]
            if not receiver_name and account_name and not account_name.isdigit():
                receiver_name = account_name
        amount = self._amount(text, lines)
        transaction_at = self._date(text)
        status = self._labeled_value(lines, ("Transaction Status", "Payment Status", "Status")) or ""
        status_ok = bool(
            re.search(r"\b(completed|complete|successful|success|paid|settled)\b", status, re.IGNORECASE)
            and not re.search(r"\b(failed|failure|reversed|cancelled|canceled|pending|not\s+completed)\b", status, re.IGNORECASE)
        )
        currency = "ETB" if re.search(r"\b(?:ETB|birr)\b", text, re.IGNORECASE) else None
        if currency is None and ("ethiopia" in text.lower() or "telebirr" in text.lower()):
            currency = "ETB"
        return {
            "payer_name": payer_name,
            "receiver_name": receiver_name,
            "receiver_account": receiver_account,
            "amount": amount,
            "transaction_at": transaction_at,
            "status_ok": status_ok,
            "currency": currency,
        }

    def _compare_claimed_receipt(self, submitted_text: str, official: dict[str, Any]) -> list[str]:
        claims = self._parse_receipt(submitted_text)
        mismatches: list[str] = []
        claimed_amount = claims.get("amount")
        official_amount = official.get("amount")
        if claimed_amount is not None and official_amount is not None and abs(claimed_amount - official_amount) > Decimal("0.01"):
            mismatches.append("amount differs")
        claimed_time = claims.get("transaction_at")
        official_time = official.get("transaction_at")
        if claimed_time and official_time and abs((claimed_time - official_time).total_seconds()) > 300:
            mismatches.append("transaction time differs")
        for label, claimed, actual in (
            ("payer name", claims.get("payer_name"), official.get("payer_name")),
            ("receiver name", claims.get("receiver_name"), official.get("receiver_name")),
        ):
            if claimed and actual and self._normalize_name(claimed) != self._normalize_name(actual):
                mismatches.append(f"{label} differs")
        return mismatches

    @staticmethod
    def _normalize_name(value: str) -> str:
        return " ".join(re.sub(r"[^\w ]", " ", value, flags=re.UNICODE).casefold().split())

    @staticmethod
    def _labeled_value(lines: list[str], labels: tuple[str, ...]) -> str | None:
        label_pattern = "|".join(re.escape(label) for label in sorted(labels, key=len, reverse=True))
        known_label = re.compile(r"^(?:" + label_pattern + r")\b", re.IGNORECASE)
        for index, line in enumerate(lines):
            match = re.match(r"^(?:" + label_pattern + r")\b\s*[:#-]?\s*(.*)$", line, re.IGNORECASE)
            if not match:
                continue
            value = match.group(1).strip(" :#-\t")
            if value and not known_label.match(value):
                return value
            for next_line in lines[index + 1:index + 4]:
                if not known_label.match(next_line):
                    return next_line.strip(" :#-\t")
        return None

    @staticmethod
    def _split_account_name(value: str | None) -> tuple[str | None, str | None]:
        if not value:
            return None, None
        match = re.match(r"^\s*([\d*Xx+ -]{4,})\s*[-–]\s*(.+)$", value)
        if match:
            return " ".join(match.group(2).split())[:150], match.group(1).strip()
        return " ".join(value.split())[:150], None

    @staticmethod
    def _amount(text: str, lines: list[str]) -> Decimal | None:
        patterns = (
            r"(?:total\s+paid\s+amount|total\s+amount|paid\s+amount|transaction\s+amount|amount)\s*[:#=-]?\s*(?:ETB\s*)?([0-9][0-9,]*(?:\.\d{1,2})?)",
            r"(?:ETB|Birr)\s*([0-9][0-9,]*(?:\.\d{1,2})?)",
        )
        for pattern in patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                try:
                    return Decimal(match.group(1).replace(",", ""))
                except InvalidOperation:
                    pass
        normalized = "\n".join(lines)
        date_amount = re.search(
            r"(?:20\d{2}[-/]\d{1,2}[-/]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?)\s*\n?\s*([0-9][0-9,]*\.\d{2})",
            normalized,
        )
        if date_amount:
            try:
                return Decimal(date_amount.group(1).replace(",", ""))
            except InvalidOperation:
                pass
        return None

    def _date(self, text: str) -> datetime | None:
        patterns = (
            r"\b20\d{2}-\d{1,2}-\d{1,2}[ T]\d{1,2}:\d{2}(?::\d{2})?(?:\s*[+-]\d{2}:?\d{2})?(?:\s*[AP]M)?\b",
            r"\b20\d{2}/\d{1,2}/\d{1,2}[ T]\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?\b",
            r"\b\d{1,2}/\d{1,2}/20\d{2}\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?\b",
            r"\b\d{1,2}-\d{1,2}-20\d{2}\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?\b",
        )
        value = next((match.group(0) for pattern in patterns if (match := re.search(pattern, text))), None)
        if not value:
            return None
        candidates = (value, value.replace(" ", "T"))
        parsed: datetime | None = None
        for candidate in candidates:
            try:
                parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
                break
            except ValueError:
                continue
        if parsed is None:
            for date_format in (
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %I:%M:%S %p", "%Y-%m-%d %I:%M %p",
                "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y/%m/%d %I:%M:%S %p", "%Y/%m/%d %I:%M %p",
                "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y %I:%M:%S %p", "%d/%m/%Y %I:%M %p",
                "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%d-%m-%Y %I:%M:%S %p", "%d-%m-%Y %I:%M %p",
            ):
                try:
                    parsed = datetime.strptime(value, date_format)
                    break
                except ValueError:
                    continue
        if parsed is not None and parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=ZoneInfo(self.config.default_timezone))
        return parsed

    @staticmethod
    def _reference_matches(reference: str, page_text: str) -> bool:
        expected = re.sub(r"[^A-Z0-9]", "", reference.upper())
        actual = re.sub(r"[^A-Z0-9]", "", page_text.upper())
        return bool(expected and expected in actual)

    @staticmethod
    def _has_receipt_data(receipt: dict[str, Any]) -> bool:
        return bool(receipt.get("amount") or receipt.get("transaction_at") or receipt.get("payer_name") or receipt.get("receiver_name"))

    @staticmethod
    def _complete_receipt(receipt: dict[str, Any]) -> bool:
        if not receipt.get("amount") or receipt["amount"] <= 0:
            return False
        if not receipt.get("currency") or not receipt.get("transaction_at"):
            return False
        if not receipt.get("payer_name") or not receipt.get("receiver_name"):
            return False
        return True
